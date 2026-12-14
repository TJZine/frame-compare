"""Workspace and input preparation logic for runs."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import structlog

import frame_compare.analysis.cache_io as cache_io
from frame_compare.analysis.errors import AnalysisCacheMissError, MetricsCalculationError
from frame_compare.config.schema import ConfigSchema
from frame_compare.errors import PathEscapesRootError
from frame_compare.orchestration.active_rect_content import (
    VSActiveRectFrameSampler,
    refine_auto_content_active_rects_for_clips,
)
from frame_compare.orchestration.analysis_policy import (
    needs_analysis,
    validate_cache_mode_flags,
    validate_skip_analysis_frame_selection_contract,
)
from frame_compare.orchestration.analysis_source import resolve_analysis_source
from frame_compare.orchestration.context import (
    ClipProbeSnapshot,
    ClipState,
)
from frame_compare.orchestration.errors import (
    DirectoryNotFoundError,
    FastestAnalysisSourceCacheOnlyError,
    MixedSourceFpsError,
)
from frame_compare.orchestration.execution_types import (
    ExecutionState,
    MetadataPrefetch,
    PrepState,
)
from frame_compare.orchestration.full_window_retry import (
    compute_selection_window_with_recovery,
    retry_runtime_failure,
)
from frame_compare.orchestration.phase_post_render import resolve_run_metadata
from frame_compare.orchestration.preflight import discover_inputs
from frame_compare.orchestration.probing.probe_cache import (
    compute_probe_cache_key,
    live_probe_fingerprint,
    load_clip_probe_cache,
    load_prepared_probe_snapshots,
    merge_shared_clip_probe_cache,
    save_clip_probe_cache,
)
from frame_compare.orchestration.probing.probe_props import compute_preserved_frame_props
from frame_compare.orchestration.run_inputs import resolve_run_workspace
from frame_compare.orchestration.selection_domain import (
    build_prepared_selection_domain,
    build_selection_domain_clips_with_diagnostics,
    metric_request_for_domain,
)
from frame_compare.orchestration.source_labels import resolve_source_label_details
from frame_compare.orchestration.source_selection import resolve_source_selection
from frame_compare.orchestration.types import (
    RunDependencies,
    RunRequest,
)
from frame_compare.services.errors import (
    GeneratedDataReservationError,
    MetadataError,
    TmdbError,
    TmdbRateLimitedError,
)
from frame_compare.services.metadata_parsing import parse_filename_with_release_identity
from frame_compare.services.release_identity import ReleaseIdentity, ShortNameSource
from frame_compare.services.run_folder import reserve_run_folder
from frame_compare.services.run_info import (
    RunInfo,
    RunInfoTmdbPrefetchFacts,
    RunInfoTmdbSkipReason,
    write_run_info,
)
from frame_compare.services.tmdb_cache import TmdbCache
from frame_compare.services.types import ParsedMetadata, TmdbMetadata
from frame_compare.utils.cancellation import cancellation_checkpoint, raise_if_cancelling
from frame_compare.utils.paths import (
    require_managed_descendant,
    require_managed_immediate_child,
)
from frame_compare.utils.types import WorkspacePaths

if TYPE_CHECKING:
    from frame_compare.vs.loader import VSLoader

log = structlog.get_logger()


async def _resolve_run_directory(
    *,
    request: RunRequest,
    workspace: WorkspacePaths,
    config: ConfigSchema,
    input_videos: list[Path],
    naming_sources: list[ShortNameSource],
    deps: RunDependencies,
    state: ExecutionState,
) -> tuple[WorkspacePaths, MetadataPrefetch]:
    await cancellation_checkpoint()
    metadata = None
    was_attempted = False
    tmdb_facts = _skipped_run_info_tmdb_prefetch_facts(
        enabled=config.tmdb.enabled,
        skip_metadata=request.skip_metadata,
        has_http_client=deps.http_client is not None,
    )
    if deps.http_client is not None and config.tmdb.enabled and not request.skip_metadata:
        try:
            metadata = await resolve_run_metadata(
                filenames=[input_videos[0].name],
                config=config,
                client=deps.http_client,
                cache=TmdbCache(workspace.shared_tmdb_cache_path),
            )
            was_attempted = True
            tmdb_facts = _attempted_run_info_tmdb_prefetch_facts(metadata)
        except (MetadataError, TmdbError, TmdbRateLimitedError) as exc:
            tmdb_facts = RunInfoTmdbPrefetchFacts(
                enabled=config.tmdb.enabled,
                attempted=True,
                resolved=False,
                failed=True,
                error_type=type(exc).__name__,
            )
            log.warning(
                "metadata_prefetch_degraded",
                filenames=[input_videos[0].name],
                error_type=type(exc).__name__,
                error=str(exc),
            )

    filenames = [video.name for video in input_videos]
    raise_if_cancelling()
    created_at = deps.clock()
    run_dir = reserve_run_folder(
        generated_root=workspace.generated_root,
        sources=naming_sources,
        tmdb_metadata=metadata,
        now=created_at,
    )
    try:
        resolved_run_dir = require_managed_immediate_child(
            workspace.generated_root,
            run_dir.path,
        )
        run_info_path = require_managed_descendant(
            resolved_run_dir,
            resolved_run_dir / "run_info.toml",
        )
        new_workspace = workspace.with_run_dir(resolved_run_dir)
    except PathEscapesRootError as exc:
        _cleanup_empty_reserved_run_dir(run_dir.path, original_error=exc)
        raise
    except (OSError, RuntimeError) as exc:
        _cleanup_empty_reserved_run_dir(run_dir.path, original_error=exc)
        raise GeneratedDataReservationError(workspace.generated_root, exc) from exc
    state.workspace = new_workspace
    state.clip_count = len(input_videos)
    raise_if_cancelling()
    try:
        write_run_info(
            run_info_path,
            RunInfo(
                created_at=created_at,
                folder_name=run_dir.folder_name,
                naming_source=run_dir.naming_source,
                source_filenames=filenames,
                tmdb=tmdb_facts,
            ),
        )
    except OSError as exc:
        _cleanup_empty_reserved_run_dir(resolved_run_dir, original_error=exc)
        raise
    return new_workspace, MetadataPrefetch(metadata=metadata, was_attempted=was_attempted)


def _skipped_run_info_tmdb_prefetch_facts(
    *,
    enabled: bool,
    skip_metadata: bool,
    has_http_client: bool,
) -> RunInfoTmdbPrefetchFacts:
    skipped_reason: RunInfoTmdbSkipReason | None = None
    if not enabled:
        skipped_reason = "disabled"
    elif skip_metadata:
        skipped_reason = "skip_metadata"
    elif not has_http_client:
        skipped_reason = "no_http_client"
    return RunInfoTmdbPrefetchFacts(
        enabled=enabled,
        attempted=False,
        resolved=False,
        failed=False,
        skipped_reason=skipped_reason,
    )


def _attempted_run_info_tmdb_prefetch_facts(
    metadata: TmdbMetadata | None,
) -> RunInfoTmdbPrefetchFacts:
    if metadata is None:
        return RunInfoTmdbPrefetchFacts(
            enabled=True,
            attempted=True,
            resolved=False,
            failed=False,
        )
    return RunInfoTmdbPrefetchFacts(
        enabled=True,
        attempted=True,
        resolved=True,
        failed=False,
        tmdb_id=metadata.tmdb_id,
        title=metadata.title,
        year=metadata.year,
        media_type=metadata.media_type,
    )


def _cleanup_empty_reserved_run_dir(run_dir: Path, *, original_error: Exception) -> None:
    try:
        run_dir.rmdir()
    except OSError as cleanup_error:
        log.warning(
            "reserved_run_cleanup_degraded",
            run_dir=str(run_dir),
            error_type=type(cleanup_error).__name__,
            error=str(cleanup_error),
        )
        original_error.add_note(
            f"Could not remove empty reserved run folder {run_dir}: {cleanup_error}"
        )


def _cached_probe_snapshots_for_cache_only(
    *,
    workspace: WorkspacePaths,
    input_videos: list[Path],
) -> dict[Path, ClipProbeSnapshot]:
    snapshots = load_prepared_probe_snapshots(_shared_probe_cache_path(workspace), input_videos)
    if snapshots is None:
        raise AnalysisCacheMissError(
            "Cached clip probe data is required to validate --from-cache-only "
            "analysis cache for the configured selection domain."
        )
    return snapshots


def _shared_probe_cache_path(workspace: WorkspacePaths) -> Path:
    return workspace.generated_root / "clip_probe.toml"


def _persist_probe_snapshots_for_run(
    *,
    workspace: WorkspacePaths,
    snapshots_by_path: dict[Path, ClipProbeSnapshot],
) -> None:
    current_entries = {
        compute_probe_cache_key(snapshot.fingerprint): snapshot
        for snapshot in snapshots_by_path.values()
        if snapshot.fingerprint.source_token is not None
    }
    run_cache_path = workspace.generated_dir / "clip_probe.toml"
    shared_cache_path = _shared_probe_cache_path(workspace)

    raise_if_cancelling()
    save_clip_probe_cache(run_cache_path, current_entries)

    raise_if_cancelling()
    merge_shared_clip_probe_cache(shared_cache_path, current_entries)


def _load_probe_snapshots(
    *,
    workspace: WorkspacePaths,
    input_videos: list[Path],
    vs_loader: VSLoader,
) -> dict[Path, ClipProbeSnapshot]:
    entries_by_key = load_clip_probe_cache(_shared_probe_cache_path(workspace))
    snapshots_by_path: dict[Path, ClipProbeSnapshot] = {}

    for path in input_videos:
        raise_if_cancelling()
        live = live_probe_fingerprint(path)
        fingerprint = live.fingerprint
        snapshot = live.find_snapshot(entries_by_key)
        if snapshot is None:
            source_info = vs_loader.load(fingerprint.path)
            preserved_props = compute_preserved_frame_props(source_info.frame_props)
            snapshot = ClipProbeSnapshot(
                fingerprint=fingerprint,
                width=source_info.width,
                height=source_info.height,
                num_frames=source_info.num_frames,
                fps=source_info.fps,
                is_hdr=source_info.is_hdr,
                hdr_metadata=source_info.hdr_metadata,
                preserved_frame_props=preserved_props,
            )
            del source_info
            if live.cache_key is not None:
                entries_by_key[live.cache_key] = snapshot

        snapshots_by_path[path] = snapshot

    return snapshots_by_path


def _validate_source_fps_compatibility(clips: list[ClipState]) -> None:
    if len(clips) < 2:
        return

    reference = clips[0]
    for comparison in clips[1:]:
        if comparison.effective_fps != reference.effective_fps:
            raise MixedSourceFpsError(
                reference_path=reference.path,
                reference_fps=reference.effective_fps,
                comparison_label=comparison.label,
                comparison_path=comparison.path,
                comparison_fps=comparison.effective_fps,
            )


async def execute_prep(
    request: RunRequest,
    deps: RunDependencies,
    state: ExecutionState,
) -> PrepState:
    preflight_start = deps.monotonic_timer()
    validate_cache_mode_flags(
        no_cache=request.no_cache,
        from_cache_only=request.from_cache_only,
    )

    workspace = resolve_run_workspace(request.inputs)
    config = request.inputs.config
    if not workspace.input_dir.exists():
        raise DirectoryNotFoundError(workspace.input_dir)
    state.phase_timings["preflight"] = max(0.0, deps.monotonic_timer() - preflight_start)

    load_sources_start = deps.monotonic_timer()
    if deps.vs_loader is None:
        from frame_compare.vs.loader import DefaultVSLoader
        from frame_compare.vs.source_index_cache import ManagedSourceIndexCache

        deps.vs_loader = DefaultVSLoader(
            memory_limit_mb=config.runtime.memory_limit_mb,
            index_cache=ManagedSourceIndexCache(workspace.generated_root),
            scan_frame_geometry=config.sources.scan_frame_geometry,
        )
    validate_skip_analysis_frame_selection_contract(
        skip_analysis=request.skip_analysis,
        config=config.analysis,
    )
    discovered_videos = discover_inputs(workspace.input_dir)
    source_selection = resolve_source_selection(
        input_dir=workspace.input_dir,
        discovered_paths=discovered_videos,
        config=config.sources,
    )
    input_videos = source_selection.ordered_paths
    overrides_by_path = dict(source_selection.overrides_by_path)
    parsed_metadata_by_path: dict[Path, ParsedMetadata] = {}
    release_identities_by_path: dict[Path, ReleaseIdentity] = {}
    for path in input_videos:
        parsed_metadata, release_identity = parse_filename_with_release_identity(
            path.name,
            parser_priority=config.sources.label_parser,
        )
        parsed_metadata_by_path[path] = parsed_metadata
        release_identities_by_path[path] = release_identity
    label_details_by_path = resolve_source_label_details(
        ordered_paths=input_videos,
        overrides_by_path=overrides_by_path,
        label_mode=config.sources.label_mode,
        label_parser=config.sources.label_parser,
        parsed_metadata_by_path=parsed_metadata_by_path,
    )
    labels_by_path = {path: detail.value for path, detail in label_details_by_path.items()}
    explicit_labels_by_path = {
        path: detail.explicit for path, detail in label_details_by_path.items()
    }
    analysis_required = not request.skip_analysis and needs_analysis(config.analysis)
    cache_only_analysis = request.from_cache_only and analysis_required
    if cache_only_analysis and config.sources.analysis_source == "fastest":
        raise FastestAnalysisSourceCacheOnlyError()

    async def reserve_run() -> tuple[WorkspacePaths, MetadataPrefetch]:
        return await _resolve_run_directory(
            request=request,
            workspace=workspace,
            config=config,
            input_videos=input_videos,
            naming_sources=[
                ShortNameSource(
                    identity=release_identities_by_path[path],
                    label=labels_by_path[path],
                    label_is_explicit=explicit_labels_by_path[path],
                    stem=path.stem,
                )
                for path in input_videos
            ],
            deps=deps,
            state=state,
        )

    # Cache-only analysis must prove the prepared domain before reserving a run folder.
    reservation = None if cache_only_analysis else await reserve_run()
    if reservation is None:
        snapshots_by_path = _cached_probe_snapshots_for_cache_only(
            workspace=workspace,
            input_videos=input_videos,
        )
    else:
        snapshots_by_path = _load_probe_snapshots(
            workspace=workspace,
            input_videos=input_videos,
            vs_loader=deps.vs_loader,
        )
        _persist_probe_snapshots_for_run(
            workspace=reservation[0], snapshots_by_path=snapshots_by_path
        )

    prepared_clips = build_selection_domain_clips_with_diagnostics(
        ordered_paths=input_videos,
        snapshots_by_path=snapshots_by_path,
        overrides_by_path=overrides_by_path,
        labels_by_path=labels_by_path,
        release_identities_by_path=release_identities_by_path,
        explicit_labels_by_path=explicit_labels_by_path,
        match_fps=config.sources.match_fps,
        active_rect_detection=config.screenshots.active_rect_detection,
    )
    clips = prepared_clips.clips
    load_source_diagnostics = prepared_clips.fps_diagnostics.messages()
    state.preflight_warnings.extend(prepared_clips.fps_diagnostics.warnings())
    _validate_source_fps_compatibility(clips)
    window_state = compute_selection_window_with_recovery(
        clips=clips,
        config=config,
        confirm=None if cache_only_analysis else deps.confirm_full_window_retry,
    )
    config = window_state.config
    selection_window = window_state.selection_window
    state.warnings.extend(window_state.warnings)
    try:
        clips, auto_warnings = refine_auto_content_active_rects_for_clips(
            clips=clips,
            selection_window=selection_window,
            detection=config.screenshots.active_rect_detection,
            sampler=VSActiveRectFrameSampler(deps.vs_loader),
            fail_closed=cache_only_analysis or window_state.override is not None,
        )
    except MetricsCalculationError as exc:
        if window_state.override is not None:
            raise retry_runtime_failure(config, exc) from exc
        raise
    state.preflight_warnings.extend(auto_warnings)
    analysis_clip = None
    if analysis_required:
        analysis_selection = resolve_analysis_source(
            selector=config.sources.analysis_source,
            input_dir=workspace.input_dir,
            clips=clips,
            vs_loader=deps.vs_loader,
        )
        analysis_clip = analysis_selection.clip
        if analysis_selection.warning is not None:
            load_source_diagnostics.append(analysis_selection.warning.text)
    selection_domain = build_prepared_selection_domain(
        clips=clips,
        analysis_clip=analysis_clip,
        config=config,
        selection_window=selection_window,
        override=window_state.override,
    )

    if reservation is None:
        cache_io.acquire_required_metrics(
            metric_request_for_domain(selection_domain, config),
            video_paths=input_videos,
            config=config.analysis,
            cache_dir=workspace.cache_dir,
            selection_domain=selection_domain.token,
        )
        reservation = await reserve_run()
        _persist_probe_snapshots_for_run(
            workspace=reservation[0], snapshots_by_path=snapshots_by_path
        )
    elif analysis_required and request.no_cache:
        fingerprint = cache_io.compute_cache_key(
            input_videos,
            config.analysis,
            selection_domain=selection_domain.token,
            metric_request=metric_request_for_domain(selection_domain, config),
        )
        cache_io.delete_metrics_cache_entry(workspace.cache_dir, fingerprint)

    reserved_workspace, metadata_prefetch = reservation
    return PrepState(
        workspace=reserved_workspace,
        config=config,
        input_videos=input_videos,
        selection_domain=selection_domain,
        clips=clips,
        metadata_prefetch=metadata_prefetch,
        load_sources_start=load_sources_start,
        load_source_diagnostics=load_source_diagnostics,
    )
