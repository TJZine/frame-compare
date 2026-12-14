// Offline motion design for the EBU harbour comparison. Times are in seconds,
// coordinates in 1920×1080 pixels. Both cuts use the same source and camera moves.
const canvas = document.querySelector("canvas");
const c = canvas.getContext("2d", {alpha: false, willReadFrequently: true});
const ink = "#10100f", paper = "#f3f2ee", brass = "#f2b061";
const images = {};
const strip = [
  [45, "Bright"], [83, "Random"], [948, "Random"],
  [1000, "User"], [1050, "Dark"], [1080, "Random"],
];
function sources(report) {
  const files = {pq: "1000 - pq10-reference.png", hlg: "1000 - hlg10-comparison.png"};
  if (report) {
    for (const [id] of strip) {
      if (id !== 1000) files[id] = id + " - pq10-reference.png";
    }
    for (const key of ["grid", "clips", "review", "bookmark", "note"]) files[key] = key + ".png";
    for (const i of [20, 50, 80]) files["s" + i] = "slider-" + i + ".png";
    for (let i = 0; i <= 24; i++) files["l" + i] = "lens-" + String(i).padStart(2, "0") + ".png";
  }
  return files;
}
async function font(family, src) {
  const face = new FontFace(family, "url(" + src + ")", {weight: "100 900"});
  document.fonts.add(await face.load());
}
async function image(key, src) {
  const img = new Image();
  img.src = src;
  await img.decode();
  images[key] = await createImageBitmap(img);
}

const clamp = x => Math.max(0, Math.min(1, x));
const mix = (a, b, t) => a + (b - a) * t;
const progress = (t, a, b) => clamp((t - a) / (b - a));
const ease = (t, a, b) => {
  const x = progress(t, a, b);
  return x ** 3 / (x ** 3 + (1 - x) ** 3);
};
const glide = (t, a, b) => (1 - Math.cos(Math.PI * progress(t, a, b))) / 2;
const settle = (t, a, b) => 1 - (1 - progress(t, a, b)) ** 4;

function layer(opacity, paint) {
  if (opacity <= 0) return;
  c.save();
  c.globalAlpha *= opacity;
  paint();
  c.restore();
}
function rect(x, y, w, h, color, radius = 0) {
  c.beginPath();
  c.roundRect(x, y, w, h, radius);
  if (color) {
    c.fillStyle = color;
    c.fill();
  }
}
function text(str, x, y, size, color = paper, weight = 625, align = "left", mono = false) {
  c.fillStyle = color;
  c.font = weight + " " + size + "px " + (mono ? "Geist-Mono" : "Geist");
  c.letterSpacing = (mono ? 0.01 : -0.042) * size + "px";
  c.textBaseline = "alphabetic";
  c.textAlign = align;
  c.fillText(str, x, y);
  return c.measureText(str).width;
}
function mono(str, x, y, size, color = brass, align = "left") {
  return text(str, x, y, size, color, 540, align, true);
}
function rise(str, x, y, size, progress, color = paper, align = "left") {
  layer(progress, () => {
    rect(0, y - size, 1920, size * 1.28);
    c.clip();
    text(str, x, y + size * (1 - progress), size, color, 640, align);
  });
}
function backdrop() {
  const glow = c.createRadialGradient(960, 500, 0, 960, 500, 1070);
  glow.addColorStop(0, "#25221e");
  glow.addColorStop(0.58, "#141311");
  glow.addColorStop(1, "#0a0a09");
  rect(0, 0, 1920, 1080, glow);
}

// The 26-unit brand geometry is shared with docs/assets/brand/logo.svg.
// Expand the mark to a full-bleed split, preserving the same cut line.
function mark(x, y, size, open = 0, split = 960, zoom = 1) {
  const u = size / 26;
  const w = mix(23 * u, 1960, open), h = mix(17 * u, 1130, open);
  const cx = mix(x, 960, open), cy = mix(y, 540, open);
  const left = cx - w / 2, top = cy - h / 2;
  const seam = mix(x, split, open);
  const radius = mix(3.5 * u, 0, open);
  const thickness = mix(1.6 * u, 3, open);
  const divider = mix(23 * u, 1100, open);
  layer(1, () => {
    rect(left, top, w, h, null, radius);
    c.clip();
    rect(seam, top, w, h, "#e9a24c");
    layer(settle(open, 0, 0.8), () => {
      const width = 1920 * zoom, height = 1080 * zoom;
      const box = [cx - width * 0.51, cy - height * 0.46, width, height];
      c.drawImage(images.hlg, ...box);
      rect(left, top, seam - left, h);
      c.clip();
      c.drawImage(images.pq, ...box);
    });
  });
  c.strokeStyle = paper;
  c.lineWidth = thickness;
  rect(left, top, w, h, null, radius);
  c.stroke();
  rect(seam - thickness / 2, cy - divider / 2, thickness, divider, paper, thickness / 2);
}
function poster() {
  const split = 1320;
  c.drawImage(images.hlg, -10, 0, 2560, 1440);
  layer(1, () => {
    rect(0, 0, split, 1080);
    c.clip();
    c.drawImage(images.pq, -10, 0, 2560, 1440);
  });
  rect(split - 2, 0, 4, 1080, paper);
  mono("PQ10", split - 34, 102, 33, ink, "right");
  mono("HLG10", split + 34, 102, 33, ink);
  const shade = c.createLinearGradient(0, 0, 1200, 0);
  shade.addColorStop(0, ink);
  shade.addColorStop(0.54, "#10100ffc");
  shade.addColorStop(1, "#10100f00");
  rect(0, 0, 1200, 1080, shade);
  mark(166, 200, 118);
  text("Frame", 100, 444, 176, paper, 675);
  text("Compare", 100, 615, 176, paper, 675);
}
function opening(t) {
  const close = ease(t, 4.1, 5.22);
  const split = 1380 - 251 * ease(t, -0.9, 1.08) + 268 * ease(t, 0.93, 2.92)
    - 100 * ease(t, 3.45, 4.57);
  mark(960, 540, 175, 1 - close, split, 1.26 - t * 0.032);
  layer(1 - ease(t, 3.74, 4.46), () => {
    const shade = c.createLinearGradient(0, 410, 0, 1080);
    shade.addColorStop(0, "#08080700");
    shade.addColorStop(1, "#070706ed");
    rect(0, 410, 1920, 670, shade);
    mono("PQ10", split - 34, 84, 30, ink, "right");
    mono("HLG10", split + 34, 84, 30, ink);
    rise("Two HDR sources.", 115, 762, 120, settle(t, -0.14, 0.86));
    rise("Frame 1000.", 115, 891, 120, settle(t, 1.13, 2.14), brass);
  });
}

function signature(t, base) {
  const expand = ease(t, 0, 1.08);
  const x = mix(960, 383, expand);
  const y = mix(540, base - 46, expand);
  mark(x, y, mix(175, 144, expand));
  layer(expand, () => {
    rect(x + 96, 0, 1420, 1080);
    c.clip();
    text("Frame Compare", 485 - 1000 * (1 - expand), base, 144, paper, 650);
  });
}
function command(t) {
  const disappear = ease(t, 9.48, 10.54);
  layer(1 - disappear, () => {
    c.translate(0, -115 * disappear);
    signature(t - 5.23, 500);
    layer(settle(t, 6.04, 6.68), () => {
      const command = "frame-compare run --skip-metadata --no-upload";
      const letters = Math.floor(command.length * progress(t, 6.29, 8.44));
      const start = 368;
      mono("$", start - 57, 641, 44);
      const width = mono(command.slice(0, letters), start, 641, 44, paper);
      if (letters < command.length || Math.sin((t - 8.4) * 9) > 0) {
        rect(start + width + 5, 601, 4, 49, brass);
      }
    });
  });
}

function selection(t) {
  const enter = settle(t, 9.84, 10.81);
  const selection = 2 * ease(t, 11.38, 12.74) + ease(t, 13.13, 14.52);
  const exit = ease(t, 15.02, 15.95);
  const center = 960 - (1 - enter) * 1070;
  const pitch = 674;
  layer(enter * (1 - exit), () => {
    c.translate(0, -36 * exit);
    rise("Choose your frames.", 960, 235, 108, settle(t, 9.95, 10.94), paper, "center");
    text("Pick a number or sample bright and dark scenes.", 960, 317,
      48, "#ccc8bf", 460, "center");
    for (let i = -14; i <= 70; i++) {
      const x = center + (i / 10 - selection) * pitch;
      const tick = i % 10 === 0 ? 29 : 11;
      rect(x - 1, 422 - tick, 2, tick, "#68665e");
    }
    rect(957, 378, 6, 58, brass);
    for (let i = 0; i < strip.length; i++) {
      const [id, label] = strip[i];
      const x = center + (i - selection) * pitch;
      const kind = label.toUpperCase();
      const selected = Math.max(0, 1 - Math.abs(i - selection));
      layer(0.48 + 0.52 * selected, () => {
        if (id !== 1000) c.drawImage(images[id], x - 320, 460, 640, 360);
        mono("FRAME " + id, x - 320, 889, 34, paper);
        mono(kind, x + 320, 889, 34, selected > 0.5 ? brass : paper, "right");
      });
    }
  });
  layer(enter * mix(0.48, 1, clamp(selection - 2)), () => {
    const x = center + (3 - selection) * pitch;
    const width = mix(640, points.canvas.width * report.width / 1280, exit);
    const y = mix(640, report.y + (points.stage.y + points.stage.height / 2) * report.width / 1280, exit);
    const frame = mix(360, points.stage.height * report.width / 1280, exit);
    const clip = Math.min(width, report.width);
    rect(x - clip / 2, y - frame / 2, clip, frame);
    c.clip();
    c.drawImage(images.pq, x - width / 2, y - width * 9 / 32, width, width * 9 / 16);
  });
}

let points;
const report = {x: 180, y: 147, width: 1560, height: 877.5};
function heading(t, start, end, title, tool) {
  const enter = settle(t, start, start + 0.75);
  const leave = ease(t, end - 0.39, end);
  layer(1 - leave, () => {
    c.translate(0, -35 * leave);
    rise(title, 181, 100, 68, enter);
    layer(enter, () => {
      mono(tool, 1664, 92, 30, brass, "right");
      mark(1710, 80, 55);
    });
  });
}
function pointer(x, y, t, hit = -20) {
  const click = progress(t, hit - 0.15, hit + 0.46);
  layer(1, () => {
    c.translate(x, y);
    if (click > 0 && click < 1) {
      c.beginPath();
      c.arc(0, 0, 6 + click * 32, 0, Math.PI * 2);
      c.strokeStyle = "rgba(253, 181, 97, " + (1 - click) + ")";
      c.lineWidth = 3;
      c.stroke();
    }
    c.scale(1 - 0.23 * Math.sin(Math.PI * click), 1 - 0.23 * Math.sin(Math.PI * click));
    c.beginPath();
    c.moveTo(0, 0);
    for (const [dx, dy] of [[0, 25], [6, 19], [11, 29], [16, 26], [11, 16], [20, 16]]) {
      c.lineTo(dx, dy);
    }
    c.closePath();
    c.strokeStyle = "#131210";
    c.lineJoin = "round";
    c.lineWidth = 2;
    c.stroke();
    c.fillStyle = "#fff";
    c.fill();
  });
}

function viewer(key, zoom, focusX, focusY, overlay) {
  const {x, y, width, height} = report;
  layer(1, () => {
    rect(x, y, width, height, "#161616", 18);
    c.clip();
    c.translate(x + width * focusX, y + height * focusY);
    const scale = zoom * width / 1280;
    c.scale(scale, scale);
    c.translate(-1280 * focusX, -720 * focusY);
    c.drawImage(images[key], 0, 0, 1280, 720);
    overlay?.();
  });
  rect(x, y, width, height, null, 18);
  c.strokeStyle = "#ffffff40";
  c.lineWidth = 1.5;
  c.stroke();
}
// The wipe is confined to the image-only close-up. Keep the surrounding UI
// and palette from one capture, so hover fades never jump between states.
function wipe(x, y) {
  const {stage, canvas} = points;
  layer(1, () => {
    rect(0, stage.y, x, stage.height);
    c.clip();
    c.drawImage(images.s80, 0, 0, 1280, 720);
  });
  // Match .rv-divider and .rv-divider-handle at the captured viewer zoom.
  const scale = canvas.width / images.pq.width;
  layer(1, () => {
    c.shadowColor = "rgba(0, 0, 0, .5)";
    c.shadowBlur = 10 * scale;
    rect(x, stage.y, 2 * scale, stage.height, "#d2ac6b");
    c.beginPath();
    c.arc(x + scale, y, 9 * scale, 0, Math.PI * 2);
    c.fillStyle = "#141414";
    c.fill();
    c.strokeStyle = "#d2ac6b";
    c.lineWidth = 2 * scale;
    c.stroke();
  });
}

function slider(t) {
  heading(t, 15.71, 23, "Open the offline report.", "SLIDER");
  const percent = 50 - 18 * glide(t, 17.74, 18.65) +
    42 * glide(t, 18.65, 20.95) - 24 * glide(t, 20.95, 22.04);
  const close = ease(t, 16.88, 17.73) - ease(t, 22.05, 22.89);
  const canvas = points.canvas;
  const x = canvas.x + canvas.width * percent / 100;
  const y = points.stage.y + points.stage.height / 2;
  const grid = points['[data-mode="grid"]'];
  const fly = ease(t, 22.32, 22.93);
  const moving = t > 17.74 && t < 22.04;
  viewer(moving ? "s20" : "s50", 1 + close * 0.68, 0.5, 0.18, () => {
    if (moving) wipe(x, y);
    layer(settle(t, 16.57, 17.2), () => {
      pointer(mix(x + 125 * (1 - ease(t, 16.65, 17.74)), grid.x, fly),
        mix(y + 94 * (1 - ease(t, 16.65, 17.74)), grid.y, fly), t, t < 21 ? 17.74 : 23);
    });
  });
}
function grid(t) {
  heading(t, 23, 27, "Spot the sailboat.", "GRID");
  const grid = points['[data-mode="grid"]'];
  const move = ease(t, 23.56, 25.04) - ease(t, 25.61, 26.88);
  layer(1, () => {
    c.translate(960, 570);
    c.scale(1 + 0.055 * move, 1 + 0.055 * move);
    c.translate(-960, -570);
    viewer("grid", 1, 0.5, 0.5, () => {
      layer(1 - ease(t, 23.44, 23.98), () => pointer(grid.x, grid.y, t, 23));
      // Draw attention to the hull on the right without covering the comparison.
      layer(settle(t, 24.44, 24.94) - ease(t, 26.07, 26.58), () => {
        c.beginPath();
        c.arc(1068, 223, 62, -Math.PI / 2, Math.PI * (2 * settle(t, 24.44, 25.4) - 0.5));
        c.lineWidth = 2.5;
        c.strokeStyle = paper;
        c.stroke();
      });
    });
  });
}
function lens(t) {
  heading(t, 27, 32, "Look closer.", "LENS");
  const index = Math.round(24 * glide(t, 28.54, 30.24));
  const close = ease(t, 27.27, 28.57) - ease(t, 30.84, 31.97);
  const {x, y} = points.lens[index];
  viewer("l" + index, 1 + close * 0.65, 0.29, 0.19, () => pointer(x, y, t));
}
function inspector(t) {
  const focus = ease(t, 37.03, 38.36);
  const zoom = 1 + 0.31 * ease(t, 32.27, 33.86) + 0.32 * focus - 0.63 * ease(t, 41.22, 42.47);
  if (t < 37) heading(t, 32, 37, "Check the HDR signals.", "CLIPS");
  else heading(t, 37, 43, "Keep notes in your browser.", "REVIEW");
  const review = points["#inspector-tab-review"];
  const bookmark = points["[data-review-bookmark]"];
  const note = points["[data-review-note]"];
  const change = ease(t, 37.53, 38.45);
  const annotate = ease(t, 38.82, 39.61);
  const shot = t < 37 ? "clips" : t < 38.48 ? "review" : t < 39.65 ? "bookmark" : "note";
  viewer(shot, zoom, 1, mix(0.59, 0.34, focus), () => {
    layer(ease(t, 35.53, 36.23) - ease(t, 39.78, 40.24), () => {
      const idle = 1 - ease(t, 35.68, 36.92);
      pointer(mix(mix(review.x, bookmark.x, change), note.x, annotate) - 130 * idle,
        mix(mix(review.y, bookmark.y, change), note.y, annotate) + 126 * idle,
        t, t < 38 ? 37 : t < 39 ? 38.48 : 39.65);
    });
  });
}

function closing(t) {
  signature(t - 43.16, 461);
  layer(settle(t, 43.82, 44.7), () => {
    mono("tjzine.github.io/frame-compare/", 960, 606, 56, brass, "center");
  });
  layer(settle(t, 43.98, 44.99), () => {
    rect(350, 820, 1220, 1, "#807569");
    text("EBU/DVB HEVC test footage © EBU  ·  CC BY 4.0", 960, 890,
      34, paper, 530, "center");
    text("Shot by Frans de Jong (EBU)  ·  PQ10 conversion by Andrew Cotton (BBC)",
      960, 942, 31, "#c5bfb6", 450, "center");
  });
}

function trailer(t) {
  backdrop();
  if (t < 5.22) opening(t);
  else if (t < 10.54) command(t);
  if (t >= 9.84 && t <= 16.02) selection(t);
  if (t >= 15.52 && t < 23) layer(ease(t, 15.52, 16), () => slider(t));
  if (t >= 23 && t < 27) grid(t);
  if (t >= 27 && t < 32) lens(t);
  if (t >= 32 && t < 43.19) {
    const fold = ease(t, 42.13, 43.14);
    layer(1 - fold, () => {
      c.translate(960, 540);
      c.scale(1 - 0.3 * fold, 1 - 0.3 * fold);
      c.translate(-960, -540);
      inspector(t);
    });
    layer(fold, () => mark(960, 540, 175));
  }
  if (t >= 43.19) closing(t);
}

// A tighter, report-led edit. Each cut lands on a steady part of its shot.
function cutdown(t) {
  if (t < 2.95) trailer(t + 0.32);
  else if (t < 7.95) trailer(17.2 + (t - 2.95) * 1.16);
  else if (t < 10.45) trailer(23 + (t - 7.95) * 1.6);
  else if (t < 13.45) trailer(27 + (t - 10.45) * 5 / 3);
  else trailer(43.19 + (t - 13.45) * 1.48);
}
function draw(edit, t) {
  if (edit === "poster") {
    poster();
    return canvas.toDataURL("image/webp", 0.94).split(",")[1];
  }
  if (edit === "cutdown") cutdown(t);
  else trailer(t);
  return canvas.toDataURL("image/png").split(",")[1];
}

function contactSheet() {
  const sheet = document.createElement("canvas");
  sheet.width = 4 * 576;
  sheet.height = 5 * 324;
  const preview = sheet.getContext("2d");
  const times = [
    0.68, 2.66, 4.66, 8.8, 11.2, 12.84, 14.65, 15.86, 16.87, 18.85,
    20.57, 22.67, 23.7, 25.48, 29.72, 31.63, 34.38, 38.81, 40.54, 47,
  ];
  times.forEach((t, i) => {
    trailer(t);
    preview.drawImage(canvas, (i % 4) * 576, Math.floor(i / 4) * 324, 576, 324);
  });
  return sheet.toDataURL("image/jpeg", 0.94).split(",")[1];
}
