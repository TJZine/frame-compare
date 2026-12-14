// All native coordinates are in the 2880 × 1800 VSView window captures.
const ice = "#a6dcf7", success = "#9cdeb5", muted = "#d2cfc8";

function highlight(x, y, w, h, color, strength) {
  layer(strength, () => {
    rect(x, y, w, h, color + "16", 7);
    c.lineWidth = 3;
    c.strokeStyle = color;
    c.stroke();
  });
}

function cue(t, start, end, title, detail) {
  const enter = settle(t, start, start + 0.46);
  const exit = glide(t, end - 0.3, end);
  layer(enter * (1 - exit), () => {
    c.translate(0, 21 * (1 - enter - exit));
    text(title, 81, detail ? 930 : 968, 67);
    if (detail) text(detail, 83, 1004, 49, muted, 475);
  });
}

function pair(t, aligned = false) {
  const zoom = 1 + 0.08 * (1 - glide(t, -0.4, 4.8));
  rise(aligned ? "The sunset lines up." : "Frame 44, two different scenes.",
    77, 249, 91, settle(t, -0.48, 0.62));
  for (const [x, key, label, frame, color] of [
    [82, aligned ? "sunset" : "day", "MASTER", aligned ? 48 : 44, brass],
    [972, "encode", "ENCODE", 44, ice],
  ]) {
    layer(1, () => {
      rect(x, 302, 866, 487, null, 18);
      c.clip();
      c.translate(x + 433, 545.5);
      c.scale(zoom, zoom);
      c.drawImage(images[key], -433, -243.5, 866, 487);
    });
    const end = x + mono(label, x, 859, 41, color);
    mono("  /  FRAME " + frame, end, 859, 41, paper);
  }
  layer(settle(t, 0.57, 1.29), () => {
    if (aligned) {
      rect(82, 924, 5, 78, success);
      mono("Encode +4f · confirmed in VSView", 126, 986, 57, success);
    } else {
      text("Match the first sunset frame in each clip.", 82, 980, 58, paper, 490);
    }
  });
}

// The magnified transport inset and the large view always use the same frame.
function step(t, shot, at, color) {
  const show = glide(t, at - 2.25, at - 1.68) - glide(t, at + 1.13, at + 1.79);
  layer(show, () => {
    c.translate(135, 639 + 36 * (1 - show));
    c.scale(1.61, 1.61);
    c.shadowBlur = 31;
    c.shadowOffsetY = 9;
    c.shadowColor = "#000a";
    rect(0, 0, 662, 92, ink, 10);
    c.shadowColor = "transparent";
    c.clip();
    c.drawImage(images[shot], 130, 1661, 662, 92, 0, 0, 662, 92);
    highlight(226, 17, 59, 62, color, 1 - glide(t, at, at + 0.38));
    highlight(554, 25, 97, 48, color, glide(t, at, at + 0.38));
    const move = glide(t, at - 1.55, at - 0.14);
    layer(1 - glide(t, at + 0.38, at + 0.81), () => {
      pointer(268 + 136 * (1 - move), 53 + 4 * (1 - move), t, at);
    });
  });
}

function browse(t) {
  const reference = t < 10;
  const at = reference ? 7 : 13;
  const color = reference ? brass : ice;
  const shot = reference ? (t < at ? "refBefore" : "ref") : (t < at ? "cmpBefore" : "cmp");
  const tabs = 1 - glide(t, 4.84, 5.95) + glide(t, 8.76, 9.8) - glide(t, 10.56, 11.67);
  const out = glide(t, 15.5, 16.51);
  const tools = glide(t, 16.56, 17.88);
  const scale = mix(0.9 + tabs * 0.88, 1756 / 2880, out) + tools * 2.12;
  const x = tools ? 1838 - 2880 * scale : 82 - 129 * scale * (1 - out);
  const y = 152 - 44 * scale;
  layer(1, () => {
    rect(82, 152, 1756, 683, null, 18);
    c.clip();
    c.translate(x, y);
    c.scale(scale, scale);
    c.drawImage(images[shot], 0, 0);
    highlight(147, 53, 313, 64, brass, 1 - glide(t, 5.01, 5.56));
    highlight(466, 53, 359, 64, ice, glide(t, 9.1, 9.68) - glide(t, 10.32, 10.92));
    const move = glide(t, 8.92, 9.91);
    layer(glide(t, 8.92, 9.25) - glide(t, 10.31, 10.78), () => {
      pointer(783 - 113 * move, 260 - 170 * move, t, 10);
    });
    highlight(155, 194, 384, 51, color, glide(t, at + 0.14, at + 0.78) - glide(t, at + 1.76, at + 2.1));
    highlight(2808, 60, 52, 50, brass, glide(t, 17.6, 18.17));
    layer(glide(t, 17.81, 18.26), () => {
      const approach = 1 - glide(t, 17.84, 18.91);
      c.translate(2837 - 136 * approach, 91 + 91 * approach);
      c.scale(0.62, 0.62);
      pointer(0, 0, t, 19);
    });
  });
  step(t, shot, at, color);
  cue(t, 4, 7, "Step forward one frame in Reference.", "Start at frame 47 in Master.");
  cue(t, 7, 10, "Master cuts to sunset at 48.", "Check the Original frame label.");
  cue(t, 10, 13, "Step forward one frame in Comparison 1.", "Start at frame 43 in Encode.");
  cue(t, 13, 16, "Encode cuts to sunset at 44.", "The unlinked Reference tab stays at 48.");
  cue(t, 16, 19, "Open the Tool Panel at the top right.");
}

function review(t) {
  const shot = t < 31 ? "ready" : "saved";
  const rows = glide(t, 22.68, 23.94);
  const confirm = glide(t, 27, 28.43);
  const offset = glide(t, 31.15, 32.46);
  const message = glide(t, 34.42, 35.42);
  // Pull back to fit both rows and their frame fields inside the same crop.
  const pullback = Math.sin(offset * Math.PI);
  const inset = 125 * (rows - confirm) + 42 * (offset - message) + 350 * pullback;
  const scale = mix(1756 / 2880, (1756 - 2 * inset) / 932, glide(t, 19.19, 20.43));
  const top = mix(mix(46 + 399 * rows, 1314, confirm), 431, offset) - 385 * message - 150 * pullback;
  layer(1, () => {
    rect(82 + inset, 152, 1756 - 2 * inset, 683, null, 18);
    c.clip();
    c.translate(1838 - inset - 2880 * scale, 152 - top * scale);
    c.scale(scale, scale);
    c.drawImage(images[shot], 0, 0);
    highlight(1952, 52, 462, 64, brass, glide(t, 20.16, 20.66) - glide(t, 21.33, 21.83));
    highlight(1954, 128, 229, 51, success, glide(t, 21.33, 21.83) - glide(t, 22.62, 22.93));
    highlight(1976, 468, 875, 182, brass, glide(t, 23.8, 24.3) - glide(t, 26.81, 27.06));
    highlight(1976, 664, 875, 191, ice, glide(t, 24.92, 25.41) - glide(t, 26.81, 27.06));
    highlight(1962, 1453, 902, 53, brass, glide(t, 28.47, 29.08) - glide(t, 30.86, 31));
    layer(glide(t, 29, 29.47) - glide(t, 31, 31.16), () => {
      const approach = 1 - glide(t, 29.13, 30.79);
      pointer(2530 + 179 * approach, 1485 + 81 * approach, t, 31);
    });
    highlight(1978, 633, 820, 76, success, glide(t, 32.45, 32.89) - glide(t, 34.14, 34.65));
    highlight(1954, 129, 506, 96, success, glide(t, 35.33, 35.81));
  });
  cue(t, 19, 23, "Choose Frame Compare Alignment Review.", "Pause and wait for “2/2 frames ready”.");
  cue(t, 23, 27, "Check both original frame numbers.", "Master at 48  ·  Encode at 44");
  cue(t, 27, 31, "Choose “Confirm matching frames” once.", "This saves the whole set.");
  cue(t, 31, 35, "Check the saved offset.", "Reference − Comparison  =  48 − 44  =  +4 frames");
  cue(t, 35, 38, "Look for “Alignment choices saved”.", "Close VSView to resume Frame Compare.");
}

const chapters = [[0, pair], [4, browse], [19, review], [38, t => pair(t - 38, true)]];
const lesson = {
  seconds: 42,
  poster: 2.6,
  assets: {
    day: "cut-Master-44.png", sunset: "cut-Master-48.png", encode: "cut-Encode-44.png",
    refBefore: "native-ref-before-window.png", ref: "native-ref-window.png",
    cmpBefore: "native-comparison-before-window.png", cmp: "native-comparison-window.png",
    ready: "native-ready-window.png", saved: "native-saved-window.png",
  },
  paint(t) {
    backdrop();
    const index = chapters.findLastIndex(([start]) => t >= start);
    const [start, show] = chapters[index];
    const wipe = glide(t, start, start + 0.47);
    if (!index || show === review || wipe === 1) return show(t);
    const x = 82 + wipe * 1756;
    layer(1, () => {
      rect(x, 115, 1920 - x, 965);
      c.clip();
      chapters[index - 1][1](start - 0.3);
    });
    layer(1, () => {
      rect(0, 115, x, 965);
      c.clip();
      show(t);
    });
    rect(x - 2, 152, 4, 860, paper);
  },
};
