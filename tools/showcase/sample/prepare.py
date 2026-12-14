"""Prepare the static web sample from a trusted, completed harbour.toml run.

From the repository root in the locked application environment, run
`uv run --no-sync python tools/showcase/sample/prepare.py <run-folder> <output>`.
Use a new staging directory outside docs. Review it before updating the site.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from urllib.parse import unquote

from PIL import Image

from frame_compare.services.report.renderer import build_html

if TYPE_CHECKING:
    from frame_compare.services.report.payload import ReportPayload

SIZE = (1920, 1080)
QUALITY = 88
SOURCES = ("pq10", "hlg10")
EXPECTED_FRAMES = [
    (45, "quantile_bright"),
    (83, "random"),
    (948, "random"),
    (1000, "user"),
    (1050, "quantile_dark"),
    (1080, "random"),
]
DOCS = Path(__file__).resolve().parents[3] / "docs"


def web_preview(path: Path) -> bytes:
    with Image.open(path, formats=["PNG"]) as image:
        if image.size != (3840, 2160):
            raise ValueError("Expected a 3840 × 2160 screenshot from harbour.toml")
        preview = image.convert("RGB").resize(SIZE, Image.Resampling.LANCZOS)
    buffer = BytesIO()
    preview.save(buffer, format="WEBP", quality=QUALITY, method=6)
    return buffer.getvalue()


def prepare(run: Path, destination: Path) -> None:
    if destination.is_symlink() or destination.exists():
        raise FileExistsError(f"Use a new staging directory: {destination}")
    destination = destination.resolve()
    if destination.is_relative_to(DOCS.resolve()):
        raise ValueError("Stage the sample outside the documentation tree")

    # Read only the generated payload. Regenerate the entire viewer with this checkout.
    run = run.resolve(strict=True)
    report = (run / "report.html").read_text(encoding="utf-8")
    marker = '<script type="application/json" id="report-data">'
    data: ReportPayload = json.loads(report.split(marker, 1)[1].split("</script>", 1)[0])
    names = [clip["display"]["filename"] for clip in data["clips"]]
    if names != ["pq10-reference.mp4", "hlg10-comparison.mp4"] or data["slowpics_url"]:
        raise ValueError("Expected the unpublished EBU/DVB harbour comparison")

    frames = data["frames"]
    if [(frame["number"], frame["category"]) for frame in frames] != EXPECTED_FRAMES:
        raise ValueError("Expected the six reviewed harbour frames and categories in run order")
    if any(pic["source_frame"] != frame["number"] for frame in frames for pic in frame["images"]):
        raise ValueError("Expected the same frame numbers in both sources")
    frames.sort(key=lambda frame: frame["number"] != 1000)
    data["title"] = "Harbour · Web preview"
    # Review records use frame ordinals. Isolate the reordered, resized sample
    # from the original run, even when a visitor imports an exported review.
    identity = hashlib.sha256(data["report_id"].encode())
    assets: dict[str, bytes] = {}
    for frame in frames:
        for source, image in zip(SOURCES, frame["images"], strict=True):
            screenshot = (run / unquote(image["src"])).resolve(strict=True)
            if not screenshot.is_relative_to(run):
                raise ValueError("Expected a screenshot inside the run folder")
            url = f"frames/{frame['number']:d}-{source}.webp"
            assets[url] = web_preview(screenshot)
            image["src"] = url
            identity.update(url.encode())
            identity.update(assets[url])
    data["report_id"] = f"report_{identity.hexdigest()[:32]}"

    # Keep the viewer's controls and scripts intact. Disclose the extra
    # web encoding next to the original rendering facts in Report Information.
    html = build_html(data).replace(
        "<head>",
        '<head>\n    <link rel="icon" href="../assets/brand/favicon.svg">',
    )
    section = '<dl class="rv-metadata-list rv-rendering-summary">'
    if html.count(section) != 1:
        raise ValueError("Check the Report Information markup before adding credits")
    credits = f"""
                        <div><dt>Web preview</dt><dd>
                            {SIZE[0]} × {SIZE[1]} lossy WebP images resized from the original 4K renders.
                            Compression can affect pixel differences.
                        </dd></div>
                        <div><dt>Timing</dt><dd>
                            Audio alignment was off. Equal frame numbers can show different moments
                            in the two streams.
                        </dd></div>
                        <div><dt>Footage</dt><dd>
                            <a class="rv-link" href="https://dvb.org/specifications/verification-validation/hevc-test-content/">EBU/DVB HEVC test content</a>
                            © EBU, shot by Frans de Jong (EBU), PQ10 conversion by Andrew Cotton (BBC),
                            <a class="rv-link" href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>.
                        </dd></div>"""
    html = html.replace(section, section + credits)
    # Use the viewer's mobile breakpoint. Its DOMContentLoaded handler restores
    # any saved preference over this first-visit default.
    html = html.replace(
        "</body>",
        """    <script>
        if (matchMedia('(max-width: 768px)').matches) ReportViewer.state.fitMode = 'height';
    </script>
</body>""",
    )
    html = "\n".join(line.rstrip() for line in html.splitlines()) + "\n"

    # Expose the staged directory only once all twelve images and the report exist.
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as scratch:
        sample = Path(scratch) / "sample"
        (sample / "frames").mkdir(parents=True)
        for url, content in assets.items():
            (sample / url).write_bytes(content)
        (sample / "report.html").write_text(html, encoding="utf-8", newline="\n")
        sample.rename(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path, help="Run folder containing report.html and screenshots")
    parser.add_argument("output", type=Path, help="New staging directory outside docs")
    args = parser.parse_args()
    prepare(args.run, args.output)
