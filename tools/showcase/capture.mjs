// Capture a fresh harbour report with the viewer's own controls, without changing its HTML.
import { mkdir, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import { withBrowser } from "./browser.mjs";

const [run, target, mode = "both"] = process.argv.slice(2);
if (!run || !target || !["docs", "film", "both"].includes(mode))
  throw new Error("Usage: node capture.mjs RUN_FOLDER CAPTURE_DIRECTORY [docs|film|both]");
const url = pathToFileURL(join(run, "report.html"));
await mkdir(target, {recursive: true});

async function capture(film) {
  const size = film ? {width: 1280, height: 720, scale: 2} : {width: 1600, height: 1000};
  await withBrowser(url, size, async ({evaluate, send, screenshot}) => {
    const box = selector => evaluate(`document.querySelector('${selector}').getBoundingClientRect().toJSON()`);
    const mouse = (type, x, y, button = "none") => send("Input.dispatchMouseEvent", {
      type, x, y, button, clickCount: type === "mouseMoved" ? 0 : 1,
    });
    const centers = {};
    async function click(selector) {
      const {x, y, width, height} = await box(selector);
      if (!width || !height) throw new Error("Control hidden: " + selector);
      const point = {x: x + width / 2, y: y + height / 2};
      centers[selector] = point;
      for (const type of ["mousePressed", "mouseReleased"]) await mouse(type, point.x, point.y, "left");
      await mouse("mouseMoved", 2, 2);
      await delay(300);
    }
    async function save(name, clip) {
      await evaluate(`Promise.all(Array.from(document.images)
        .filter(img => img.getAttribute('src') && img.getClientRects().length)
        .map(img => img.decode())).then(() => new Promise(resolve =>
          requestAnimationFrame(() => requestAnimationFrame(() => resolve(true)))))`);
      await writeFile(join(target, name + ".png"), await screenshot(clip));
    }
    await delay(600);
    // Fill the stage horizontally using the viewer's zoom control.
    const setZoom = async (value) => evaluate(`(() => {
      const zoom = document.querySelector('#zoom-range');
      zoom.value = ${value} || Math.ceil(innerWidth / document.querySelector('.rv-left img').naturalWidth * 100) / 100;
      zoom.dispatchEvent(new Event('input', {bubbles:true}));
    })()`);
    await setZoom(0);
    await delay(300);
    await evaluate(`(() => {
      const select = document.querySelector('#frame-select');
      select.value = Array.from(select.options).find(o => o.text.includes('1000')).value;
      select.dispatchEvent(new Event('change', {bubbles:true}));
    })()`);
    await delay(700);
    if (!await evaluate("document.querySelector('.rv-left img').src.includes('1000')"))
      throw new Error("Expected frame 1000");
    const stage = await box(".rv-viewer-stage");
    const canvas = await box(".rv-canvas");
    const center = stage.y + stage.height / 2;
    if (film) {
      centers.stage = stage;
      centers.canvas = canvas;
      for (const percent of [20, 50, 80]) {
        const x = canvas.x + canvas.width * percent / 100;
        await mouse("mousePressed", x, center, "left");
        await mouse("mouseReleased", x, center, "left");
        const divider = await box(".rv-divider");
        if (Math.abs(divider.x - x) > 3) throw new Error("Divider missed " + x);
        await save("slider-" + percent);
      }
      await mouse("mousePressed", size.width / 2, center, "left");
      await mouse("mouseReleased", size.width / 2, center, "left");
    } else {
      await save("report-overview");
    }

    await click('[data-mode="grid"]');
    await setZoom(1);
    await delay(300);
    await save(film ? "grid" : "report-grid");
    await click('[data-mode="slider"]');
    await setZoom(0);
    await delay(300);
    await click("#btn-lens");
    await click("#btn-lens-zoom-out");
    await click("#btn-lens-zoom-out");
    // Park the magnifier to the left, clear of its sampling path along the hull.
    await evaluate(`(() => {
      const grip = document.querySelector('[data-lens-drag-handle]');
      for (let step = 0; step < 50 && grip.getBoundingClientRect().x > 510; ++step)
        grip.dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft', shiftKey:true, bubbles:true}));
    })()`);
    await delay(300);
    if ((await box("#rv-lens")).right > size.width / 2) throw new Error("Lens obscures the sailboat");
    centers.lens = [];
    for (let i = 0; i < (film ? 25 : 1); ++i) {
      const x = Math.round(canvas.x + canvas.width * (film ? .635 + .0021 * i : .66));
      const y = Math.round(canvas.y + canvas.height * (film ? .369 + .00025 * i : .372));
      await mouse("mouseMoved", x, y);
      await delay(i === 0 ? 350 : 20);
      centers.lens.push({x, y});
      await save(film ? "lens-" + String(i).padStart(2, "0") : "report-lens");
    }
    await click("#btn-lens");
    await click("#btn-inspector");
    await click("#inspector-tab-clips");
    await save(film ? "clips" : "report-inspector");
    if (film) {
      await click("#inspector-tab-review");
      await save("review");
      await click("[data-review-bookmark]");
      await save("bookmark");
      await click("[data-review-note]");
      await send("Input.insertText", {text: "Check the highlights around the sailboat."});
      await delay(700);
      await save("note");
      await writeFile(join(target, "coordinates.json"), JSON.stringify(centers, null, 2));
    } else {
      await click("#btn-inspector-close");
      await click("#btn-info");
      const {x, y, width, height} = await box("#info-modal .rv-modal-content");
      await save("report-information", {x, y, width, height, scale: 1});
    }
  });
}

if (mode !== "docs") await capture(true);
if (mode !== "film") await capture(false);
