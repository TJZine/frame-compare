// Node + Chromium + FFmpeg. The browser draws one frame at a time, independent
// of playback speed. Lossless RGB frames go straight to both encoders.
import { spawn } from "node:child_process";
import { once } from "node:events";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pipeline } from "node:stream/promises";
import { withBrowser } from "../browser.mjs";

const lessons = {
  alignment: "AUDIO ALIGNMENT",
  vsview: "VSVIEW ALIGNMENT REVIEW",
};
const [run, captures, output, target = "all", preview] = process.argv.slice(2);
const isLesson = Object.hasOwn(lessons, target);
if (!output || (!isLesson && !["all", "trailer", "poster", "cutdown", "proof"].includes(target))
    || (preview !== undefined && (!isLesson || preview !== "proof"))) {
  throw new Error("Usage: node render.mjs RUN_FOLDER CAPTURES OUTPUT [all|trailer|poster|cutdown|proof|LESSON [proof]]\nLessons: "
    + Object.keys(lessons).join(", "));
}

const fps = 30;
const credits = [
  "EBU/DVB HEVC Test Content © EBU, shot by Frans de Jong (EBU).",
  "HLG to PQ10 conversion by Andrew Cotton (BBC). Tonemapped, cropped and edited.",
  "https://dvb.org/specifications/verification-validation/hevc-test-content/",
  "CC BY 4.0 https://creativecommons.org/licenses/by/4.0/",
].join(" ");
const timing = {trailer: 50, cutdown: 18};

async function encode(edit, evaluate) {
  // Keep color tags on the filtered frames. Some scale builds discard the
  // output-option primaries and transfer characteristics when decoding PNGs.
  const quality = [
    "-vf", "scale=out_color_matrix=bt709:out_range=tv,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709",
    "-metadata", "comment=" + (edit === "alignment"
      ? "Frame Compare. Illustrative waveforms and timing example." : credits),
  ];
  const master = edit === "trailer" ? [
    ...quality, "-c:v", "prores_ks", "-profile:v", "3", "-pix_fmt", "yuv422p10le",
    join(output, "master.mov"),
  ] : [];
  const ffmpeg = spawn("ffmpeg", [
    "-v", "error", "-y", "-f", "image2pipe", "-framerate", String(fps), "-c:v", "png", "-i", "-",
    ...master, ...quality, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20",
    "-g", String(fps * 3), "-movflags", "+faststart", join(output, edit + ".mp4"),
  ], {stdio: ["pipe", "ignore", "inherit"], windowsHide: true});
  const closed = once(ffmpeg, "close");
  async function* frames() {
    const count = fps * timing[edit];
    for (let i = 0; i < count; i++) {
      if (i % (fps * 5) === 0) console.log(edit, i, "/", count);
      const data = await evaluate(isLesson
        ? `lessonFrame(${i / fps})`
        : `draw("${edit}", ${i / fps})`);
      yield Buffer.from(data, "base64");
    }
  }
  try {
    const [[code]] = await Promise.all([closed, pipeline(frames(), ffmpeg.stdin)]);
    if (code !== 0) throw new Error("FFmpeg failed with exit code " + code);
  } finally {
    if (ffmpeg.exitCode === null && ffmpeg.signalCode === null) ffmpeg.kill();
  }
}

await mkdir(output, {recursive: true});
await withBrowser("data:text/html,<canvas width=1920 height=1080></canvas>",
  {width: 1920, height: 1080}, async ({evaluate}) => {
    await evaluate(await readFile(new URL("./timeline.js", import.meta.url), "utf8"));
    for (const family of ["Geist", "Geist-Mono"]) {
      const file = new URL(`../../../docs/assets/fonts/${family.toLowerCase()}-latin-wght-normal.woff2`,
        import.meta.url);
      const data = await readFile(file, "base64");
      await evaluate(`font("${family}", "data:font/woff2;base64,${data}")`);
    }
    const needsUI = target !== "poster" && !isLesson;
    if (needsUI) {
      const positions = JSON.parse(await readFile(join(captures, "coordinates.json"), "utf8"));
      await evaluate(`points = ${JSON.stringify(positions)}`);
    }
    if (isLesson) {
      await evaluate(`const lessonTitle = ${JSON.stringify(lessons[target])};`);
      await evaluate(await readFile(new URL(`./${target}.js`, import.meta.url), "utf8"));
      await evaluate(await readFile(new URL("./lesson.js", import.meta.url), "utf8"));
      timing[target] = await evaluate("lesson.seconds");
    }
    const assets = await evaluate(isLesson ? "lesson.assets" : `sources(${needsUI})`);
    for (const [key, file] of Object.entries(assets)) {
      const base = file.endsWith("-reference.png") || file.endsWith("-comparison.png")
        ? join(run, "screenshots") : captures;
      const data = await readFile(join(base, file), "base64");
      await evaluate(`image("${key}", "data:image/png;base64,${data}")`);
    }
    if (isLesson) {
      const poster = await evaluate('lessonFrame(lesson.poster, true)');
      await writeFile(join(output, target + ".webp"), Buffer.from(poster, "base64"));
      if (preview) {
        const sheet = await evaluate("lessonSheet()");
        await writeFile(join(output, target + ".jpg"), Buffer.from(sheet, "base64"));
      } else {
        await encode(target, evaluate);
      }
      return;
    }
    if (target === "all" || target === "poster") {
      const data = await evaluate('draw("poster", 0)');
      await writeFile(join(output, "poster.webp"), Buffer.from(data, "base64"));
    }
    if (target === "all" || target === "proof") {
      const data = await evaluate("contactSheet()");
      await writeFile(join(output, "proof.jpg"), Buffer.from(data, "base64"));
    }
    for (const edit of Object.keys(timing)) {
      if (target === "all" || target === edit) await encode(edit, evaluate);
    }
  });
