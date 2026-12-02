# Security Policy

## Supported Versions

| Version | Supported          |
| ------- | ------------------ |
| 0.7.x   | :white_check_mark: |

## Reporting a Vulnerability

We take security seriously. If you discover a security vulnerability in Frame Compare, please report it responsibly.

### How to Report

1. Use [GitHub's private vulnerability report form](https://github.com/TJZine/frame-compare/security/advisories/new)
   if available, or email **<zine96@proton.me>**. Keep the report private.
2. Redact credentials, webhook URLs, private media, and unrelated personal paths.
3. Include:
   - Description of the vulnerability
   - Steps to reproduce
   - Potential impact
   - Any suggested fixes (optional)

### What to Expect

- **Acknowledgment**: Within 48 hours of your report
- **Initial Assessment**: Within 1 week
- **Resolution Timeline**: Depends on severity, typically 30-90 days

### Security Considerations

Frame Compare handles local video files and optional network operations. Key security areas include:

- **Path boundaries.** Media may be read from outside the workspace. The selected
  config file and `paths.config_dir` must resolve inside the workspace after
  symlink resolution. The installed Windows shim may also select its exact
  `%LOCALAPPDATA%/Programs/FrameCompare/state/config.toml` fallback. Redirected
  fallback paths are rejected. Run folders, durable source indexes, other caches
  and reports stay inside the resolved generated-data root. Preset writes have
  their own workspace policy. Frame Compare's managed loader treats all
  media-adjacent L-SMASH-Works indexes as inert. See the
  [source-index boundary](docs/current-architecture.md#shared-caches-and-decoder-indexes).
- **Native media admission.** Every L-SMASH-Works open, including a warm managed
  open, checks ffprobe headers for an allowed container, exactly one playable
  video stream, valid video stream indices, and bounded visible and reported
  coded dimensions. A playable stream with unknown coded dimensions can use a
  private cache-free open. The native decoder also enforces a pixel limit.
  Referencing formats such as ffconcat are rejected before native decoding.
  The bounded full frame-geometry scan is opt-in (`sources.scan_frame_geometry`,
  default `false`). With scanning enabled, a warm managed open can reuse matching
  scan evidence when the source, probe, policy, runtime, and index still match.
  See the
  [source admission rules](docs/current-architecture.md#shared-caches-and-decoder-indexes).
- **Subprocess hardening.** External tool invocations use argument vectors,
  independent stdout/stderr limits and bounded timeouts. The shared child
  environment filter removes known Frame Compare credentials, including
  `FRAME_COMPARE_TMDB` and `FRAME_COMPARE_SLOWPICS` section JSON and their
  credential-specific nested variables, case-insensitively. This also applies
  to the desktop broker and the browser or clipboard handlers it launches.
  The Windows launch and assignment limits are described under
  [external boundaries](docs/current-architecture.md#external-boundaries).
- **Network Operations**: slow.pics upload and webhook delivery are opt-in, and TMDB lookups run only when an API key is configured. Webhook delivery requires an HTTPS URL, follows no redirects, and keeps the URL out of diagnostics.
- **Release integrity.** Windows CI runs Syft and Grype on the producer ZIP.
  The scanner and publisher each fetch that artifact by ID and check its SHA-256
  against the build output. Compare your download with the matching `.zip.sha256`
  from the same GitHub release. The checksum verifies byte equality and relies on
  the release page as the source of the expected hash. The
  [final-artifact gate](docs/ENGINEERING_RUNBOOK.md#final-artifact-security-evidence)
  describes scanner coverage and review.

For implementation details, see [Current architecture](docs/current-architecture.md).

## Security-Related Error Codes

| Code    | Description                                          |
| ------- | ---------------------------------------------------- |
| FC-3009 | Path escapes its permitted root (blocked) |

All error families and exit codes are listed in the [CLI contract](docs/current-cli-contract.md#exit-codes-and-error-families).
