"""Markup and payload contract tests for the report renderer module."""

from __future__ import annotations

import html as html_module
import re
from copy import deepcopy
from typing import cast

import pytest

from frame_compare.services.report.payload import (
    ReportClipPayload,
    ReportFramePayload,
    ReportImagePayload,
    ReportPayload,
    ReportTonemapSettingsPayload,
)
from frame_compare.services.report.renderer import build_html
from frame_compare.services.report.viewer import get_js
from tests.services.report_viewer_contracts import (
    SelectParser,
    find_all,
    find_children,
    parse_definition_pairs,
    parse_elements,
    parse_info_modal,
    parse_start_tags,
    report_payload,
    require_first,
    script_payload,
)

__all__ = ["report_payload"]


def test_build_html_renders_only_safe_slowpics_links(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)
    info_modal = parse_info_modal(html)

    assert 'href="https://slow.pics/c/abc?x=1&amp;y=2"' in html
    assert 'target="_blank"' in html
    assert 'rel="noopener noreferrer"' in html
    assert "View on slow.pics" in html
    assert info_modal.links["slow.pics"] == "https://slow.pics/c/abc?x=1&y=2"
    assert info_modal.general["slow.pics"] == "https://slow.pics/c/abc?x=1&y=2"

    unsafe_payload: ReportPayload = {**report_payload, "slowpics_url": "javascript:alert(1)"}
    unsafe_html = build_html(unsafe_payload)
    unsafe_info_modal = parse_info_modal(unsafe_html)

    assert "javascript:alert(1)" in unsafe_html
    assert 'href="javascript:alert(1)"' not in unsafe_html
    assert "View on slow.pics" not in unsafe_html
    assert "slow.pics" not in unsafe_info_modal.links
    assert unsafe_info_modal.general["slow.pics"] == "javascript:alert(1)"

    no_upload_payload: ReportPayload = {**report_payload, "slowpics_url": None}
    no_upload_html = build_html(no_upload_payload)
    no_upload_info_modal = parse_info_modal(no_upload_html)

    assert "View on slow.pics" not in no_upload_html
    assert 'class="rv-link"' not in no_upload_html
    assert no_upload_info_modal.general["slow.pics"] == "Not uploaded"


def test_build_html_emits_empty_report_information_containers_for_viewer_fill(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)

    assert find_all(document, tag="li", class_name="rv-clip-meta-item") == []
    assert "rv-clip-meta-release" not in html
    clips_mount = require_first(document, tag="ol", attr_name="data-info-clips", attr_value=None)
    assert clips_mount.children == []
    empty_mount = require_first(document, tag="p", attr_name="data-info-clips-empty")
    assert "hidden" in empty_mount.attrs
    shared_mount = require_first(document, tag="p", attr_name="data-info-clips-shared")
    assert shared_mount.text == ""
    require_first(document, tag="dd", attr_name="data-info-opens-in")
    require_first(document, tag="dd", attr_name="data-info-default-pair")


@pytest.mark.parametrize(
    ("frame_count", "expected"),
    [
        (1, "1 frame · 2 sources"),
        (2, "2 frames · 2 sources"),
    ],
)
def test_build_html_report_information_content_counts_frames(
    report_payload: ReportPayload, frame_count: int, expected: str
) -> None:
    payload: ReportPayload = {
        **report_payload,
        "stats": {"frame_count": frame_count, "clip_count": 2},
    }
    html = build_html(payload)
    assert parse_info_modal(html).general["Content"] == expected


@pytest.mark.parametrize(
    ("short", "detail", "expected"),
    [
        ("Reference micro", "Reference control", "Reference micro · Reference control"),
        (
            "AMZN WEB-DL · DV HDR · LARK",
            "2160p · AMZN WEB-DL · DV HDR · LARK",
            "AMZN WEB-DL · DV HDR · LARK · 2160p",
        ),
        ("Custom · Cut", "custom · cut", "Custom · Cut"),
    ],
)
def test_build_html_renders_frame_and_clip_selectors(
    report_payload: ReportPayload, short: str, detail: str, expected: str
) -> None:
    report_payload["clips"][0]["display"].update(micro=short, control=detail)
    html = build_html(report_payload)
    parser = SelectParser()
    parser.feed(html)

    assert parser.selects["frame-select"].attrs["aria-label"] == "Select frame"
    assert [option.text for option in parser.selects["frame-select"].options] == [
        "Frame 10 • Selected",
        "Frame 20 • Scene Cuts",
    ]
    assert parser.selects["left-select"].attrs["aria-label"] == "Left clip"
    reference = next(
        option for option in parser.selects["left-select"].options if option.text == expected
    )
    assert "selected" in reference.attrs
    assert reference.attrs["title"] == "Reference primary <unsafe> — reference exact <unsafe>.mkv"
    assert reference.attrs["aria-label"] == reference.attrs["title"]
    assert reference.attrs["value"] == "0"
    assert parser.selects["right-select"].attrs["aria-label"] == "Right clip"
    assert parser.selects["right-select"].options[0].text == expected
    candidate = next(
        option
        for option in parser.selects["right-select"].options
        if option.text == "Encode micro · Encode control"
    )
    assert "selected" in candidate.attrs
    assert candidate.attrs["title"] == 'Encode primary "unsafe" — encode exact "unsafe".mkv'
    assert candidate.attrs["aria-label"] == candidate.attrs["title"]
    assert candidate.attrs["value"] == "1"
    assert parser.selects["active-select"].attrs["aria-label"] == "Single clip"
    active_reference = next(
        option for option in parser.selects["active-select"].options if option.text == expected
    )
    assert "selected" in active_reference.attrs


def test_build_html_renders_mode_aware_clip_controls(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    tags = parse_start_tags(html)

    pair_controls = require_first(
        document, tag="div", attr_name="data-control-scope", attr_value="pair"
    )
    active_controls = require_first(
        document, tag="div", attr_name="data-control-scope", attr_value="active"
    )
    mode_controls = require_first(document, tag="div", class_name="rv-mode-controls")
    context_zone = require_first(document, tag="div", class_name="rv-context-zone")
    mode_buttons = find_children(mode_controls, tag="button")
    assert [button.attrs["data-mode"] for button in mode_buttons] == [
        "slider",
        "overlay",
        "diff",
        "blink",
        "grid",
    ]
    mode_purpose_titles = {
        "slider": "Slider (S) — reveal spatial differences",
        "overlay": "Single clip view (O) — inspect one source",
        "diff": "Difference (D) — locate changed pixels",
        "blink": "Blink (B) — alternate the selected pair",
        "grid": "Grid (G) — scan sources together",
    }
    for button in mode_buttons:
        assert button.attrs["title"] == mode_purpose_titles[cast(str, button.attrs["data-mode"])]
    assert "rv-context-controls" in pair_controls.classes
    assert "rv-context-controls" in active_controls.classes
    assert pair_controls in context_zone.children
    assert active_controls in context_zone.children
    assert [child.attrs["id"] for child in pair_controls.children] == [
        "left-select",
        "btn-swap-clips",
        "right-select",
    ]
    frame_controls = require_first(document, class_name="rv-frame-controls")
    assert [child.attrs["id"] for child in frame_controls.children] == [
        "btn-prev",
        "frame-select",
        "btn-next",
        "active-filter-badge",
    ]
    actions = require_first(document, class_name="rv-bar-actions")
    assert [child.attrs["id"] for child in find_children(actions, tag="button")] == [
        "btn-inspector",
        "btn-info",
        "btn-help",
    ]
    assert require_first(context_zone, element_id="alignment-status")
    assert "role" not in context_zone.attrs
    assert pair_controls.attrs["aria-label"] == "Comparison pair"
    assert active_controls.attrs["aria-label"] == "Single clip"
    assert "hidden" in active_controls.attrs
    assert tags.by_id["left-select"][1]["aria-label"] == "Left clip"
    assert tags.by_id["right-select"][1]["aria-label"] == "Right clip"
    assert tags.by_id["active-select"][1]["aria-label"] == "Single clip"
    assert tags.by_id["btn-swap-clips"][0] == "button"
    assert 'data-mode="overlay" role="radio"' in html


def test_build_html_exposes_viewer_only_grid_controls_and_empty_mount(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    tags = parse_start_tags(html)

    grid_button = require_first(document, tag="button", attr_name="data-mode", attr_value="grid")
    grid_controls = require_first(
        document, tag="div", attr_name="data-control-scope", attr_value="grid"
    )
    grid = require_first(document, tag="section", element_id="rv-grid")
    cells = require_first(grid, tag="div", attr_name="data-grid-cells")

    assert grid_button.attrs["aria-label"] == "Grid mode"
    assert grid_controls.attrs["aria-label"] == "Grid clips"
    assert "hidden" in grid_controls.attrs
    assert tags.by_id["btn-grid-prev"][1]["aria-label"] == "Previous grid clips"
    assert tags.by_id["btn-grid-next"][1]["aria-label"] == "Next grid clips"
    assert grid.attrs["aria-label"] == "Grid comparison"
    assert "hidden" in grid.attrs
    assert cells.children == []
    assert script_payload(html)["default_mode"] == "slider"
    assert html.count('id="viewer-live"') == 1


def test_build_html_keeps_ten_plus_long_label_clips_reachable_and_mobile_safe(
    report_payload: ReportPayload,
) -> None:
    long_label = "Reference candidate with a very long release label and source annotation "
    clips: list[ReportClipPayload] = [
        {
            **report_payload["clips"][0],
            "name": f"clip-{idx + 1}",
            "label": f"{long_label}{idx + 1:02d}",
            "display": {
                "primary": f"{long_label}{idx + 1:02d}",
                "release": "",
                "control": f"{long_label}{idx + 1:02d}",
                "micro": f"Clip {idx + 1:02d}",
                "filename": f"clip-{idx + 1}.mkv",
            },
        }
        for idx in range(12)
    ]
    frames: list[ReportFramePayload] = [
        {
            **report_payload["frames"][0],
            # Selector markup consumes only clip/src from this partial image fixture.
            "images": cast(
                list[ReportImagePayload],
                [{"clip": clip["name"], "src": f"{clip['name']}/10.png"} for clip in clips],
            ),
        }
    ]
    payload: ReportPayload = {
        **report_payload,
        "stats": {"frame_count": 1, "clip_count": 12},
        "clips": clips,
        "frames": frames,
    }

    parser = SelectParser()
    parser.feed(build_html(payload))
    for select_id in ("left-select", "right-select", "active-select"):
        options = parser.selects[select_id].options
        assert len(options) == 12
        assert options[9].attrs["value"] == "9"
        assert options[11].attrs["value"] == "11"
        assert options[11].text.endswith("12")


def test_build_html_renders_frame_metadata_and_category_filters(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    parser = SelectParser()
    parser.feed(html)

    filters = require_first(
        document, tag="div", attr_name="data-control-scope", attr_value="frame-filters"
    )
    assert filters.attrs["aria-label"] == "Frame category filters"
    all_filter = require_first(
        filters, tag="button", attr_name="data-category-key", attr_value="__fc_all__"
    )
    assert all_filter.attrs["aria-pressed"] == "true"
    selected_filter = require_first(
        filters, tag="button", attr_name="data-category", attr_value="selected"
    )
    scene_cut_filter = require_first(
        filters, tag="button", attr_name="data-category", attr_value="scene-cut"
    )
    assert selected_filter.attrs["aria-pressed"] == "false"
    assert scene_cut_filter.attrs["aria-pressed"] == "false"
    assert parser.selects["frame-select"].options[1].attrs["data-category"] == "scene-cut"
    assert "Source frame 10</span>" not in html
    item = require_first(
        document,
        tag="button",
        class_name="rv-filmstrip-item",
        attr_name="data-category",
        attr_value="scene-cut",
    )
    assert require_first(item, class_name="rv-filmstrip-number").text == "20"
    assert require_first(item, class_name="rv-filmstrip-label").text == "Scene Cuts"
    assert selected_filter.text == "Selected (1)"
    assert scene_cut_filter.text == "Scene Cuts (1)"
    assert not find_all(document, class_name="rv-filmstrip-accent")


def test_build_html_keeps_shortcut_help_and_omits_redundant_footer(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)

    assert 'id="help-modal"' in html
    assert "Viewer Shortcuts" in html
    assert 'class="rv-footer"' not in html
    assert "Use arrow keys to navigate" not in html
    assert html.count('id="report-data"') == 1


@pytest.mark.parametrize(
    "timestamp",
    [
        "2026-09-04T14:29:22.256990+00:00",
        "2026-09-04T23:59:59.123456-04:00",
        "2026-09-04T00:00:00Z",
        'unknown "<date>"',
    ],
)
def test_build_html_generated_timestamp(report_payload: ReportPayload, timestamp: str) -> None:
    html = build_html({**report_payload, "generated_at": timestamp})
    document = parse_elements(html)
    info = require_first(document, element_id="info-modal")
    date = require_first(info, tag="time")
    assert find_all(document, tag="time") == [date]
    assert date.attrs["title"] == date.attrs["datetime"] == date.text == timestamp
    assert script_payload(html)["generated_at"] == timestamp
    assert parse_info_modal(html).general["Generated"] == timestamp


def test_build_html_renders_header_metadata(report_payload: ReportPayload) -> None:
    title = "OwL vs english-dub-only +1 more"
    html = build_html({**report_payload, "title": title})
    tags = parse_start_tags(html)
    info_modal = parse_info_modal(html)
    elements = parse_elements(html)
    help_button = require_first(elements, tag="button", element_id="btn-help")
    info_button = require_first(elements, tag="button", element_id="btn-info")
    inspector_button = require_first(elements, tag="button", element_id="btn-inspector")
    help_icon = require_first(help_button, tag="svg")
    info_icon = require_first(info_button, tag="svg")
    inspector_icon = require_first(inspector_button, tag="svg")

    controls = require_first(elements, class_name="rv-controls")
    assert controls.children == [
        require_first(controls, class_name=name)
        for name in ("rv-title-stepper", "rv-mode-controls", "rv-context-zone", "rv-bar-actions")
    ]
    heading = require_first(controls, class_name="rv-title-stepper")
    assert heading.children == [
        require_first(heading, class_name=name) for name in ("rv-title", "rv-frame-controls")
    ]
    title_element = require_first(controls, class_name="rv-title")
    assert title_element.text == title_element.attrs["title"] == title
    assert require_first(elements, tag="title").text == f"{title} - Frame Compare Report"
    assert not find_all(elements, class_name="rv-header")
    assert not find_all(controls, class_name="rv-meta")
    assert info_modal.general["Content"] == "2 frames · 2 sources"
    assert info_modal.general["Generated"] == "2026-05-22T12:00:00+00:00"
    assert tags.by_id["btn-help"][1]["class"] == "rv-header-help-btn"
    assert tags.by_id["btn-info"][1]["class"] == "rv-header-info-btn"
    assert tags.by_id["btn-info"][1]["title"] == "Report information"
    assert tags.by_id["btn-inspector"][0] == "button"
    assert tags.by_id["btn-inspector"][1]["class"] == "rv-header-inspector-btn"
    assert tags.by_id["btn-inspector"][1]["type"] == "button"
    assert tags.by_id["btn-inspector"][1]["aria-controls"] == "rv-inspector"
    assert tags.by_id["btn-inspector"][1]["aria-expanded"] == "false"
    assert tags.by_id["btn-inspector"][1]["aria-label"] == "Open Inspector"
    assert tags.by_id["btn-inspector"][1]["title"] == "Inspector (I)"
    for icon in (help_icon, info_icon, inspector_icon):
        assert icon.attrs["aria-hidden"] == "true"
        assert icon.attrs["focusable"] == "false"
    assert inspector_button.text == "Inspector"
    assert info_modal.attrs["class"] == "rv-modal"
    assert info_modal.attrs["aria-hidden"] == "true"
    assert info_modal.attrs["role"] == "dialog"
    assert info_modal.section_headings == ["General", "Sources", "Rendering"]
    assert info_modal.general == {
        "Title": title,
        "Report ID": "report_0123456789abcdef0123456789abcdef",
        "Generated": "2026-05-22T12:00:00+00:00",
        "Content": "2 frames · 2 sources",
        "Opens in": "",
        "Default pair": "",
        "slow.pics": "https://slow.pics/c/abc?x=1&y=2",
        "Tonemap": "Not applied",
    }
    # Source cards, the shared fps line, Opens in, and Default pair are filled
    # at startup by the viewer's Inspector clip-card builder; Python emits
    # only the containers (covered in the Node inspector harness).


def test_build_html_renders_applied_tonemap_disclosure_with_all_effective_settings(
    report_payload: ReportPayload,
) -> None:
    settings: ReportTonemapSettingsPayload = {
        "enabled": True,
        "preset": "reference",
        "tonemap_speed": "quality",
        "tone_curve": "bt2390",
        "target_nits": 100,
        "source_peak": None,
        "dynamic_peak_detection": True,
        "dst_min_nits": 0.18,
        "knee_offset": 1.0,
        "smoothing_period": 45.0,
        "scene_threshold_low": 0.8,
        "scene_threshold_high": 2.4,
        "percentile": 99.995,
        "gamut_mapping": 1,
        "metadata": 0,
        "use_dovi": False,
        "contrast_recovery": 0.3,
        "gamma_lift": False,
    }
    payload: ReportPayload = {
        **report_payload,
        "rendering": {
            **report_payload["rendering"],
            "tonemap": {
                "ran": True,
                "requested": settings,
                "shared": {
                    "implementation": "libplacebo",
                    "algorithm": "bt2390",
                    "effective_controls": {
                        key: value
                        for key, value in settings.items()
                        if key not in ("enabled", "preset", "tone_curve", "source_peak")
                    },
                },
            },
        },
    }
    html = build_html(payload)
    assert "BT.2390 · 100 nits" in html
    details = require_first(parse_elements(html), tag="details", class_name="rv-tonemap-details")
    assert "open" not in details.attrs
    pairs = parse_definition_pairs(details)
    assert pairs["Tonemap speed"] == "Quality"
    assert pairs["Dynamic peak detection"] == "On"
    assert pairs["Gamma lift"] == "Off"
    assert "Source peak" not in pairs
    assert pairs["Smoothing period"] == "45 frames"
    assert pairs["Scene thresholds"] == "0.8 low · 2.4 high"
    assert pairs["Gamut mapping"] == "Perceptual"
    assert pairs["Metadata mode"] == "Automatic selection"
    assert "Scene threshold low" not in pairs
    assert "Scene threshold high" not in pairs
    assert pairs["Dolby Vision metadata use"] == "Off"


@pytest.mark.parametrize(
    ("field", "label", "value", "expected"),
    [
        ("gamut_mapping", "Gamut mapping", 0, "Clip"),
        ("output_encoding", "Image encoding", "srgb", "sRGB"),
        ("frame_policy", "Frame processing", "independent_frames", "Independent frames"),
        ("gamut_mapping", "Gamut mapping", 1, "Perceptual"),
        ("gamut_mapping", "Gamut mapping", 2, "Soft clip"),
        ("gamut_mapping", "Gamut mapping", 3, "Relative"),
        ("gamut_mapping", "Gamut mapping", 4, "Saturation"),
        ("gamut_mapping", "Gamut mapping", 5, "Absolute"),
        ("gamut_mapping", "Gamut mapping", 6, "Desaturate"),
        ("gamut_mapping", "Gamut mapping", 7, "Darken"),
        ("gamut_mapping", "Gamut mapping", 8, "Highlight"),
        ("gamut_mapping", "Gamut mapping", 9, "Linear"),
        ("gamut_mapping", "Gamut mapping", 42, "42"),
        ("metadata", "Metadata mode", 0, "Automatic selection"),
        ("metadata", "Metadata mode", 1, "None"),
        ("metadata", "Metadata mode", 2, "HDR10 (static)"),
        ("metadata", "Metadata mode", 3, "HDR10+ (MaxRGB)"),
        ("metadata", "Metadata mode", 4, "Luminance (CIE Y)"),
        ("metadata", "Metadata mode", 9, "9"),
    ],
)
def test_build_html_tonemap_labels(
    report_payload: ReportPayload, field: str, label: str, value: int, expected: str
) -> None:
    payload = deepcopy(report_payload)
    payload["rendering"]["tonemap"] = {
        "ran": True,
        "requested": None,
        "shared": {
            "implementation": "libplacebo",
            "algorithm": "bt2390",
            "effective_controls": {field: value},
        },
    }
    html = build_html(payload)
    details = require_first(parse_elements(html), tag="details", class_name="rv-tonemap-details")
    assert parse_definition_pairs(details)[label] == expected


def test_build_html_discloses_fast_default_peak_note(
    report_payload: ReportPayload,
) -> None:
    payload = deepcopy(report_payload)
    payload["rendering"]["tonemap"] = {
        "ran": True,
        "requested": None,
        "shared": {
            "implementation": "libplacebo",
            "algorithm": "bt2390",
            "effective_controls": {
                "tonemap_speed": "fast",
                "frame_policy": "shared_stateless",
            },
        },
    }
    clip = payload["clips"][1]
    clip["signal"]["hdr_static"] = {
        "mastering_min_nits": 0.005,
        "mastering_max_nits": 4000.0,
        "max_cll": None,
        "max_fall": None,
    }
    clip["presentation"] = {
        "state": "hdr_tonemapped",
        "tonemap": {
            "implementation": "libplacebo",
            "algorithm": "bt2390",
            "target_nits": 100,
            "source_peak_nits": 1000,
            "source_peak_origin": "default",
            "effective_controls": {
                "tonemap_speed": "fast",
                "frame_policy": "shared_stateless",
            },
            "fallback_cause": None,
        },
    }

    html = build_html(payload)

    details = require_first(parse_elements(html), tag="details", class_name="rv-tonemap-details")
    pairs = parse_definition_pairs(details)
    assert pairs["Frame processing"] == "Shared (metadata peak, no per-frame measurement)"
    assert pairs["Source peak note"] == (
        "Fast mode used the default 1000-nit input hint because no usable MaxCLL was available."
    )


def test_build_html_avoids_inline_styles(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)
    tags = parse_start_tags(html)

    assert tags.tags_with_style == []


def test_build_html_exposes_current_frame_metadata_hooks(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)

    assert "data-current-frame-label" in html
    assert "data-current-frame-category-divider" in html
    assert "data-current-frame-category" in html


def test_build_html_positions_stage_labels_outside_image_layers(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    stage = require_first(document, tag="div", class_name="rv-viewer-stage")
    canvas = require_first(stage, tag="div", class_name="rv-canvas")
    stage_labels = require_first(stage, tag="div", class_name="rv-stage-labels")

    assert stage.attrs["role"] == "region"
    assert stage.attrs["aria-label"] == "Comparison viewer"
    assert canvas.attrs["role"] == "img"
    assert canvas.attrs["aria-label"] == "Comparison image canvas"
    assert "aria-hidden" not in stage_labels.attrs
    require_first(stage_labels, tag="div", element_id="label-left")
    require_first(stage_labels, tag="div", element_id="label-right")
    for layer_class in ("rv-left", "rv-right"):
        layer = require_first(canvas, tag="div", class_name=layer_class)
        assert not find_all(layer, element_id="label-left")
        assert not find_all(layer, element_id="label-right")


def test_build_html_renders_empty_viewer_hooks_for_empty_payload(
    report_payload: ReportPayload,
) -> None:
    payload: ReportPayload = {
        **report_payload,
        "stats": {"frame_count": 0, "clip_count": 0},
        "clips": [],
        "frames": [],
    }

    html = build_html(payload)

    assert (
        '<div id="viewer-status" class="rv-status" role="status" aria-live="polite" hidden></div>'
        in html
    )
    assert '<div class="rv-empty-state" data-empty-state hidden></div>' in html
    assert 'class="rv-filmstrip-item"' not in html


def test_build_html_avoids_duplicate_category_labels_when_label_matches_category(
    report_payload: ReportPayload,
) -> None:
    payload: ReportPayload = {
        **report_payload,
        "frames": [
            {
                "number": 10,
                "label": "Motion",
                "detail": "Selected comparison frame",
                "category": "motion",
                "images": report_payload["frames"][0]["images"],
            },
        ],
        "stats": {"frame_count": 1, "clip_count": 2},
    }

    html = build_html(payload)

    document = parse_elements(html)
    assert require_first(document, tag="span", class_name="rv-filmstrip-number").text == "10"
    assert require_first(document, tag="span", class_name="rv-filmstrip-label").text == "Motion"
    assert "Motion • Motion" not in html


def test_build_html_uses_internal_category_keys_for_reserved_category_text(
    report_payload: ReportPayload,
) -> None:
    payload: ReportPayload = {
        **report_payload,
        "frames": [
            {
                **report_payload["frames"][0],
                "category": "__all__",
            },
            report_payload["frames"][1],
        ],
    }

    html = build_html(payload)
    document = parse_elements(html)
    parser = SelectParser()
    parser.feed(html)

    all_filter = require_first(
        document, tag="button", attr_name="data-category-key", attr_value="__fc_all__"
    )
    assert all_filter.attrs["aria-pressed"] == "true"
    reserved_filter = require_first(
        document, tag="button", attr_name="data-category", attr_value="__all__"
    )
    assert reserved_filter.attrs["data-category-key"] != "__all__"
    reserved_option = parser.selects["frame-select"].options[0]
    assert reserved_option.attrs["data-category"] == "__all__"
    assert reserved_option.attrs["data-category-key"] != "__all__"
    assert find_all(
        document,
        tag="button",
        class_name="rv-filmstrip-item",
        attr_name="data-category",
        attr_value="__all__",
    )
    assert 'data-category-key="__all__"' not in html


def test_build_html_uses_payload_default_selection_for_clip_controls(
    report_payload: ReportPayload,
) -> None:
    payload: ReportPayload = {
        **report_payload,
        "default_selection": {
            "left_clip_index": 1,
            "right_clip_index": 0,
        },
    }

    parser = SelectParser()
    parser.feed(build_html(payload))

    left_selected = [
        option.text
        for option in parser.selects["left-select"].options
        if "selected" in option.attrs
    ]
    right_selected = [
        option.text
        for option in parser.selects["right-select"].options
        if "selected" in option.attrs
    ]
    active_selected = [
        option.text
        for option in parser.selects["active-select"].options
        if "selected" in option.attrs
    ]

    assert left_selected == ["Encode micro · Encode control"]
    assert right_selected == ["Reference micro · Reference control"]
    assert active_selected == ["Encode micro · Encode control"]


def test_build_html_renders_viewport_audit_controls(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    stage = require_first(document, tag="div", class_name="rv-viewer-stage")
    controls = require_first(document, tag="div", class_name="rv-controls")
    palette = require_first(document, tag="div", class_name="rv-viewport-palette")

    assert palette.attrs["role"] == "toolbar"
    assert palette.attrs["aria-label"] == "Viewport controls"
    assert palette.attrs["data-orientation"] == "horizontal"
    assert palette.attrs["data-proximity"] == "near"
    assert controls.attrs["role"] == "toolbar"
    assert stage.attrs["aria-label"] == "Comparison viewer"

    alignment_status = require_first(document, tag="div", element_id="alignment-status")
    assert "rv-alignment-status" in alignment_status.classes
    assert "hidden" in alignment_status.attrs
    assert not alignment_status.text
    assert alignment_status.attrs["role"] == "status"
    assert alignment_status.attrs["aria-live"] == "polite"
    fit_group = require_first(palette, tag="div", attr_name="role", attr_value="radiogroup")
    assert fit_group.attrs["aria-label"] == "Fit mode"
    fit_buttons = {
        child.attrs.get("data-fit"): child
        for group in find_children(palette, tag="div", class_name="rv-palette-group")
        for child in group.children
        if child.tag == "button" and "data-fit" in child.attrs
    }
    # Fit width (data-fit="width") is a removed control: only actual size and fit
    # height remain, and no orphan button/separator is left in its place.
    assert set(fit_buttons) == {"actual", "height"}
    assert fit_buttons["actual"].attrs["aria-label"] == "Actual size"
    assert fit_buttons["height"].attrs["aria-label"] == "Fit height"
    assert 'data-fit="width"' not in html
    assert "Fit width" not in html

    tags = parse_start_tags(html)
    btn_align_toggle = tags.by_id["btn-align-toggle"][1]
    assert btn_align_toggle["aria-label"] == "Image offset settings"
    assert btn_align_toggle["title"] == "Spatial image offset settings"
    assert tags.by_id["alignment-preset"][1]["aria-label"] == "Image offset preset"
    assert tags.by_id["align-x"][1]["aria-label"] == "Manual horizontal image offset"
    assert tags.by_id["align-y"][1]["aria-label"] == "Manual vertical image offset"
    btn_alignment_reset = tags.by_id["btn-alignment-reset"][1]
    assert btn_alignment_reset["aria-label"] == "Reset image offset"
    assert btn_alignment_reset["title"] == "Reset image offset"
    align_popover = require_first(palette, tag="div", element_id="align-popover")
    offset_note = require_first(align_popover, tag="p", class_name="rv-inspector-note")
    assert offset_note.text == "Spatial adjustment only; does not change source-frame timing."
    fullscreen_button = require_first(palette, tag="button", element_id="btn-fullscreen")
    assert fullscreen_button.attrs["aria-label"] == "Enter fullscreen"
    assert fullscreen_button.attrs["aria-pressed"] == "false"
    assert 'id="btn-focus-mode"' not in html
    overlays_button = require_first(palette, tag="button", element_id="btn-overlays")
    assert overlays_button.attrs["aria-label"] == "Hide source labels"
    assert overlays_button.attrs["title"] == "Hide source labels (H)"
    assert overlays_button.text == "Source labels"
    assert "HUD" not in html
    lens_button = require_first(palette, tag="button", element_id="btn-lens")
    assert lens_button.attrs["aria-label"] == "Turn lens on"
    blink_controls = require_first(
        palette, tag="div", attr_name="data-control-scope", attr_value="blink"
    )
    assert "hidden" in blink_controls.attrs
    blink_pause = require_first(blink_controls, tag="button", element_id="btn-blink-pause")
    assert blink_pause.attrs["aria-label"] == "Pause blink"
    assert blink_pause.attrs["aria-pressed"] == "false"
    blink_status = require_first(blink_controls, tag="span", element_id="blink-status")
    assert blink_status.attrs["role"] == "status"
    assert blink_status.attrs["aria-live"] == "polite"

    active_filter_badge = require_first(document, tag="span", element_id="active-filter-badge")
    assert "rv-active-filter-badge" in active_filter_badge.classes
    assert "hidden" in active_filter_badge.attrs

    orientation_button = require_first(palette, tag="button", element_id="btn-palette-orientation")
    assert orientation_button.attrs["aria-label"] == "Toggle palette orientation"


def test_build_html_renders_inspector_drawer(report_payload: ReportPayload) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)

    inspector = require_first(document, tag="aside", element_id="rv-inspector")
    assert "rv-inspector" in inspector.classes
    assert inspector.attrs["aria-hidden"] == "true"
    assert inspector.attrs["aria-labelledby"] == "rv-inspector-title"
    assert "inert" in inspector.attrs
    tablist = require_first(inspector, tag="div", attr_name="role", attr_value="tablist")
    assert tablist.attrs["aria-label"] == "Inspector tabs"
    tab_names = [
        child.attrs.get("data-inspector-tab") for child in tablist.children if child.tag == "button"
    ]
    assert tab_names == ["frame", "clips", "align", "review"]
    tab_labels = {
        "frame": "Frame",
        "clips": "Clips",
        "align": "Image offset",
        "review": "Review",
    }
    for tab in ("frame", "clips", "align", "review"):
        tab_button = require_first(
            tablist, tag="button", attr_name="data-inspector-tab", attr_value=tab
        )
        assert tab_button.attrs["tabindex"] == "-1"
        assert tab_button.text == tab_labels[tab]
        panel = require_first(inspector, element_id=f"inspector-panel-{tab}")
        assert panel.attrs["tabindex"] == "-1"

    assert "data-inspector-frame-identity" in html
    assert "data-inspector-frame-detail-row" in html
    assert "data-inspector-frame-position" in html
    assert "data-inspector-source-frames" in html
    assert "data-inspector-clips-shared" in html
    assert "data-inspector-clips" in html
    assert "data-inspector-align-pair" in html
    live = require_first(document, tag="div", element_id="viewer-live")
    assert live.attrs["role"] == "status"
    assert live.attrs["aria-live"] == "polite"
    for button_id in (
        "btn-inspector-close",
        "btn-inspector-reset-current-align",
        "btn-inspector-reset-all-align",
    ):
        button = require_first(inspector, tag="button", element_id=button_id)
        assert button.attrs["tabindex"] == "-1"
    assert "inspector-tab-export" not in html
    assert "inspector-panel-export" not in html
    assert "data-inspector-export-title" not in html
    assert "data-inspector-export-id" not in html
    assert "data-inspector-export-generated" not in html
    assert "data-inspector-export-slowpics" not in html
    assert "data-inspector-export-summary" not in html
    review_panel = require_first(inspector, element_id="inspector-panel-review")
    assert not find_all(review_panel, attr_name="data-review-preview")
    review_note = require_first(review_panel, tag="textarea", attr_name="data-review-note")
    review_note_count = require_first(review_panel, tag="span", attr_name="data-review-note-count")
    assert "maxlength" not in review_note.attrs  # The controller limits Unicode scalars.
    assert review_note_count.text == "0 / 1000"
    assert require_first(review_panel, tag="input", attr_name="data-review-bookmark")
    assert require_first(review_panel, tag="select", attr_name="data-review-tag")
    assert require_first(review_panel, tag="select", attr_name="data-review-preferred")
    assert require_first(review_panel, tag="input", attr_name="data-review-import")
    review_status = require_first(review_panel, attr_name="data-review-status")
    assert "role" not in review_status.attrs
    assert "aria-live" not in review_status.attrs
    static_note = require_first(review_panel, tag="p", class_name="rv-inspector-note")
    assert static_note.text == (
        "Notes are not stored in the report file. Export review JSON to keep or transfer them."
    )
    export_button = require_first(review_panel, tag="button", attr_name="data-review-export")
    assert export_button.text == "Export review JSON"
    import_button = require_first(
        review_panel, tag="button", attr_name="data-review-import-trigger"
    )
    assert import_button.text == "Import review JSON"
    assert "Reset all image offsets</button>" in html
    assert "Reset this pair&#x27;s offset</button>" in html or (
        "Reset this pair's offset</button>" in html
    )
    assert html.count("Spatial adjustment only; does not change source-frame timing.") == 2
    assert html.count('id="viewer-live"') == 1
    assert "inspector-panel-pixel" not in html
    assert "Pixel value unavailable" not in html
    assert "data-focus-frame" not in html
    assert "data-focus-mode" not in html
    assert "data-focus-pair" not in html


def test_build_html_renders_lens_stage_controls(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)
    stage = require_first(document, tag="div", class_name="rv-viewer-stage")
    palette = require_first(stage, tag="div", class_name="rv-viewport-palette")
    lens_button = require_first(palette, tag="button", element_id="btn-lens")
    assert lens_button.attrs["aria-label"] == "Turn lens on"
    assert lens_button.attrs["aria-pressed"] == "false"
    assert lens_button.attrs["title"] == "Toggle lens (L)"

    target = require_first(stage, tag="span", element_id="rv-lens-target")
    assert "hidden" in target.attrs
    lens = require_first(stage, tag="aside", element_id="rv-lens")
    assert lens.attrs["aria-label"] == "Image magnification lens"
    assert lens.attrs["data-size"] == "medium"
    assert "data-comparison" not in lens.attrs
    for image_role in ("active", "difference"):
        assert (
            len(
                find_all(
                    lens,
                    tag="img",
                    attr_name="data-lens-image",
                    attr_value=image_role,
                )
            )
            == 1
        )
    assert find_all(lens, tag="img", attr_name="data-lens-image", attr_value="comparison") == []
    assert find_all(lens, tag="span", attr_name="data-lens-role") == []
    assert find_all(lens, tag="span", class_name="rv-lens-fixed-status") == []
    assert "COMPARE" not in html
    assert ">Fixed<" not in html
    assert require_first(lens, tag="span", attr_name="data-lens-status", attr_value="active")
    assert require_first(lens, tag="span", attr_name="data-lens-identity", attr_value="active")
    caption = require_first(lens, tag="div", class_name="rv-lens-caption")
    assert "hidden" in caption.attrs
    grip = require_first(lens, tag="button", attr_name="data-lens-drag-handle")
    assert grip.attrs["aria-label"] == "Move lens window"
    assert not find_all(lens, tag="div", class_name="rv-lens-titlebar")
    assert not find_all(lens, tag="button", element_id="btn-lens-settings")

    settings = require_first(stage, tag="div", element_id="lens-settings-popover")
    assert settings.attrs["role"] == "dialog"
    assert "hidden" in settings.attrs
    settings_trigger = require_first(palette, tag="button", element_id="btn-lens-settings")
    assert settings_trigger.attrs["aria-controls"] == "lens-settings-popover"
    assert not find_all(palette, tag="div", element_id="lens-settings-popover")
    assert not find_all(lens, tag="div", element_id="lens-settings-popover")
    assert find_all(settings, tag="input", element_id="lens-comparison-enabled") == []
    assert find_all(settings, attr_name="data-lens-current-source") == []
    assert find_all(settings, attr_name="data-lens-comparison-settings") == []
    assert (
        require_first(
            settings, tag="button", attr_name="data-lens-marker", attr_value="ring"
        ).attrs["aria-checked"]
        == "true"
    )
    assert (
        require_first(
            settings, tag="button", attr_name="data-lens-caption", attr_value="off"
        ).attrs["aria-checked"]
        == "true"
    )
    assert (
        require_first(settings, tag="button", attr_name="data-lens-caption", attr_value="on").attrs[
            "aria-checked"
        ]
        == "false"
    )
    assert not find_all(stage, attr_name="data-lens-behavior")
    assert not find_all(lens, tag="canvas")
    assert 'id="btn-inspect"' not in html


def test_build_html_renders_keyboard_help_accessibility_hooks(
    report_payload: ReportPayload,
) -> None:
    html = build_html(report_payload)
    document = parse_elements(html)

    modal = require_first(document, tag="div", element_id="help-modal")
    assert "rv-modal" in modal.classes
    assert modal.attrs["aria-hidden"] == "true"
    assert modal.attrs["role"] == "dialog"
    assert modal.attrs["aria-modal"] == "true"
    assert modal.attrs["aria-labelledby"] == "help-modal-title"
    assert modal.attrs["tabindex"] == "-1"
    shortcut_rows = find_all(modal, tag="div", class_name="rv-shortcut-row")
    assert len(shortcut_rows) >= 6
    assert "Toggle Focus" not in modal.text
    assert "HUD" not in modal.text
    shortcut_labels = {require_first(row, tag="span").text for row in shortcut_rows}
    assert "Toggle source labels" in shortcut_labels

    baked_text_note = require_first(modal, tag="p", class_name="rv-inspector-note")
    assert baked_text_note.text == (
        "Hiding source labels changes only this viewer; baked screenshot text is unaffected."
    )

    legend_grids = find_all(modal, tag="div", class_name="rv-legend-grid")
    assert len(legend_grids) == 2
    fit_legend_rows = find_all(legend_grids[0], tag="div", class_name="rv-legend-row")
    assert [
        (require_first(row, tag="span", class_name="rv-key").text, row.children[1].text)
        for row in fit_legend_rows
    ] == [("1:1", "Actual size"), ("↕", "Fit height")]
    assert "Fit width" not in modal.text

    mode_legend_rows = find_all(legend_grids[1], tag="div", class_name="rv-legend-row")
    assert [
        (require_first(row, tag="span", class_name="rv-key").text, row.children[1].text)
        for row in mode_legend_rows
    ] == [
        ("Slider", "Reveal spatial differences"),
        ("Single", "Inspect one source"),
        ("Diff", "Locate changed pixels"),
        ("Blink", "Alternate the selected pair"),
        ("Grid", "Scan sources together"),
    ]


def test_build_html_embeds_json_without_raw_script_terminators(
    report_payload: ReportPayload,
) -> None:
    hazardous_title = '</script><script>alert("x")</script>&'
    hazardous_payload: ReportPayload = {**report_payload, "title": hazardous_title}

    html = build_html(hazardous_payload)
    marker = '<script type="application/json" id="report-data">'
    start = html.index(marker) + len(marker)
    end = html.index("</script>", start)
    json_text = html[start:end]

    assert hazardous_title not in html
    assert "&lt;/script&gt;&lt;script&gt;alert" in html
    assert "</script>" not in json_text
    assert "<script>" not in json_text
    assert "\\u003c/script\\u003e" in json_text
    assert "\\u0026" in json_text
    assert script_payload(html)["title"] == hazardous_title


def test_build_html_toggles_filmstrip_visibility(report_payload: ReportPayload) -> None:
    visible_html = build_html(report_payload, include_filmstrip=True)
    visible_document = parse_elements(visible_html)
    visible_panel = require_first(visible_document, tag="section", class_name="rv-bottom-panel")
    visible_panel_bar = require_first(visible_panel, tag="div", class_name="rv-bottom-panel-bar")
    visible_filter_group = require_first(visible_panel_bar, tag="div", class_name="rv-filter-group")
    visible_filmstrip_controls = require_first(
        visible_panel_bar, tag="div", class_name="rv-filmstrip-controls"
    )
    visible_toggle = require_first(
        visible_filmstrip_controls, tag="button", element_id="btn-filmstrip-toggle"
    )

    assert visible_panel.attrs["data-filmstrip-enabled"] == "true"
    assert visible_panel.attrs["aria-label"] == "Frame filmstrip"
    assert visible_filter_group.attrs["data-control-scope"] == "frame-filters"
    assert visible_filter_group.attrs["aria-label"] == "Frame category filters"
    assert visible_toggle.attrs["type"] == "button"
    assert visible_toggle.attrs["aria-expanded"] == "true"
    assert visible_toggle.attrs["aria-label"] == "Collapse filmstrip controls"

    size_buttons = {
        child.attrs.get("data-filmstrip-size"): child
        for size_control in find_children(
            visible_filmstrip_controls, tag="div", class_name="rv-filmstrip-size-control"
        )
        for child in size_control.children
        if child.tag == "button"
    }
    assert size_buttons["compact"].attrs["role"] == "radio"
    assert size_buttons["compact"].attrs["aria-checked"] == "false"
    assert size_buttons["normal"].attrs["role"] == "radio"
    assert size_buttons["normal"].attrs["aria-checked"] == "true"
    assert "active" in size_buttons["normal"].classes
    assert size_buttons["large"].attrs["role"] == "radio"
    assert size_buttons["large"].attrs["aria-checked"] == "false"
    visible_filmstrip = require_first(visible_document, tag="nav", class_name="rv-filmstrip")
    assert visible_filmstrip.attrs["aria-label"] == "Frame thumbnails"
    assert visible_filmstrip.attrs["aria-hidden"] == "false"
    assert find_all(visible_filmstrip, tag="button", class_name="rv-filmstrip-item")

    hidden_html = build_html(report_payload, include_filmstrip=False)
    hidden_document = parse_elements(hidden_html)
    hidden_panel = require_first(hidden_document, tag="section", class_name="rv-bottom-panel")
    hidden_toggle = require_first(hidden_panel, tag="button", element_id="btn-filmstrip-toggle")

    assert hidden_panel.attrs["data-filmstrip-enabled"] == "false"
    assert hidden_panel.attrs["aria-label"] == "Frame filmstrip"
    assert hidden_toggle.attrs["type"] == "button"
    assert hidden_toggle.attrs["aria-expanded"] == "false"
    assert hidden_toggle.attrs["aria-label"] == "Filmstrip disabled"
    assert "disabled" in hidden_toggle.attrs
    hidden_filmstrip = require_first(hidden_document, tag="nav", class_name="rv-filmstrip")
    assert "rv-filmstrip--hidden" in hidden_filmstrip.classes
    assert hidden_filmstrip.attrs["aria-label"] == "Frame thumbnails disabled"
    assert hidden_filmstrip.attrs["aria-hidden"] == "true"
    assert not find_all(hidden_filmstrip, tag="button", class_name="rv-filmstrip-item")


def test_report_viewer_assets_and_markup_stay_offline(report_payload: ReportPayload) -> None:
    js = get_js()
    js_urls = re.findall(r'https?://[^\s\'"<>]+', js)
    for url in js_urls:
        if not url.startswith(("http://www.w3.org/", "https://www.w3.org/")):
            raise AssertionError(f"Found forbidden external URL in JS: {url}")

    rendered_html = build_html(report_payload)
    html_urls = re.findall(r'https?://[^\s\'"<>]+', rendered_html)
    allowed_html_urls = {
        "http://www.w3.org/2000/svg",
        "https://www.w3.org/2000/svg",
    }
    if report_payload["slowpics_url"] is not None:
        allowed_html_urls.add(report_payload["slowpics_url"])
        allowed_html_urls.add(html_module.escape(report_payload["slowpics_url"], quote=True))
        allowed_html_urls.add(report_payload["slowpics_url"].replace("&", "\\u0026"))
    for url in html_urls:
        if url not in allowed_html_urls:
            raise AssertionError(f"Found forbidden external URL in HTML: {url}")
