// Export to a staging directory for review before updating docs/images.
import { execFileSync } from "node:child_process";
import { mkdir, readdir } from "node:fs/promises";
import { join } from "node:path";

const [run, captures, diagnosticRun, output] = process.argv.slice(2);
if (!output) throw new Error("Usage: node stills.mjs RUN_FOLDER CAPTURES DIAGNOSTIC_RUN OUTPUT");
await mkdir(output, {recursive:true});

function webp(source, name, filter) {
  execFileSync("ffmpeg", [
    "-v", "error", "-nostdin", "-y", "-i", source,
    ...(filter ? ["-vf", filter] : []),
    "-map_metadata", "-1", "-c:v", "libwebp", "-compression_level", "6", "-quality", "90",
    join(output, name + ".webp"),
  ], {stdio:"inherit"});
}

for (const panel of ["overview", "grid", "inspector", "information", "lens"]) {
  webp(join(captures, "report-" + panel + ".png"), "report-" + panel);
}

const screenshots = join(run, "screenshots");
for (const name of await readdir(screenshots)) {
  const frame = name.match(/^(\d+) - pq10-reference\.png$/);
  if (frame) webp(join(screenshots, name), "home-strip-" + frame[1], "scale=480:270:flags=lanczos");
}
for (const source of ["pq10-reference", "hlg10-comparison"]) {
  webp(join(screenshots, "1000 - " + source + ".png"),
    "home-frame-" + source.split("-")[0], "scale=1600:900:flags=lanczos");
}
webp(join(diagnosticRun, "screenshots", "1000 - hlg10-comparison.png"),
  "hdr-diagnostic-overlay", "crop=1920:1080:0:0");
