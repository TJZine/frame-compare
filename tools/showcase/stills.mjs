// Export to a staging directory for review before updating docs/images.
import { execFileSync } from "node:child_process";
import { mkdirSync, statSync } from "node:fs";
import { join } from "node:path";

const [run, captures, diagnosticRun, output] = process.argv.slice(2);
if (!output) throw new Error("Usage: node stills.mjs RUN_FOLDER CAPTURES DIAGNOSTIC_RUN OUTPUT");

function webp(source, name, filter) {
  execFileSync("ffmpeg", [
    "-v", "error", "-nostdin", "-y", "-i", source,
    ...(filter ? ["-vf", filter] : []),
    "-map_metadata", "-1", "-c:v", "libwebp", "-compression_level", "6", "-quality", "90",
    join(output, name + ".webp"),
  ], {stdio: "inherit"});
}

const screenshots = join(run, "screenshots");
// The homepage uses the six reviewed frames from sample/prepare.py.
const frames = [45, 83, 948, 1000, 1050, 1080];
const stills = [];
for (const panel of ["overview", "grid", "inspector", "information", "lens"]) {
  stills.push([join(captures, `report-${panel}.png`), `report-${panel}`]);
}
for (const id of frames) {
  stills.push([join(screenshots, `${id} - pq10-reference.png`),
    `home-strip-${id}`, "scale=480:270:flags=lanczos"]);
}
for (const source of ["pq10-reference", "hlg10-comparison"]) {
  stills.push([join(screenshots, `1000 - ${source}.png`),
    "home-frame-" + source.split("-")[0], "scale=1600:900:flags=lanczos"]);
}
stills.push([join(diagnosticRun, "screenshots", "1000 - hlg10-comparison.png"),
  "hdr-diagnostic-overlay", "crop=1920:1080:0:0"]);

const inputs = new Set(stills.map(([source]) => source));
const missing = [...inputs].filter(path => !statSync(path, {throwIfNoEntry: false})?.isFile());
if (missing.length) throw new Error("Missing still inputs:\n" + missing.join("\n"));

mkdirSync(output, {recursive: true});
for (const [source, name, filter] of stills) webp(source, name, filter);
