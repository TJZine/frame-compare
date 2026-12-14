// Independent illustration. The harbour demo itself has no audio.
const ice = "#c6def4", soft = "#d0ccc3";
const pitch = 68, span = pitch * 20;

// Draw one deterministic pattern relative to its main transient. Moving the
// source by one frame shifts every bar by exactly one division of the ruler.
function amplitude(i) {
  const peak = (x, width) => Math.exp(-(((i - x) / width) ** 2));
  const body = 5 + 43 * peak(-79, 10) + 20 * peak(-58, 13) + 30 * peak(-28, 7)
    + 80 * peak(0, 7.5) + 42 * peak(13, 13) + 33 * peak(49, 7)
    + 45 * peak(77, 11) + 17 * peak(97, 4) + 53 * peak(131, 8);
  return body * (0.70 + 0.25 * Math.cos(1.61 * i) + 0.12 * Math.cos(0.35 * i));
}

function waveform(y, frame, color, t, skipped) {
  const start = -pitch * skipped;
  const peak = start + frame * pitch;
  rect(0, y - 1, span, 2, color + "47");
  layer(1, () => {
    rect(0, y - 119, span, 238);
    c.clip();
    // Follow the same features on both tracks while comparing the outcomes.
    const scan = peak + pitch * mix(-15, 15, progress(t - (t < 10 ? 5 : 10), 0, 2.9));
    const light = c.createLinearGradient(scan - 205, 0, scan + 205, 0);
    light.addColorStop(0, color);
    light.addColorStop(0.5, "#fffaf0");
    light.addColorStop(1, color);
    for (let i = -144; i <= 144; i++) {
      const x = peak + i * pitch / 12;
      if (x < -3 || x > span + 3) continue;
      const height = amplitude(i) * (0.42 + 0.58 * settle(t - x / span, -0.24, 0.69));
      rect(x - 2.05, y - height, 4.1, height * 2, light, 2);
    }
    // Emphasize the four leading frames immediately before they slide away.
    if (frame === 12) layer(glide(t, 12.3, 13.25), () => {
      rect(start, y - 112, pitch * 4, 224, color + "22");
      rect(start + pitch * 4 - 2, y - 112, 2, 224, color);
    });
  });
}

function pair(t, ref, comp, shift) {
  for (let i = 0; i <= 20; i++) {
    const x = pitch * i;
    rect(x, -111, 1, 480, "#ffffff19");
    rect(x, -111, 2, 11, "#ffffff65");
    rect(x, 358, 2, 11, "#ffffff65");
  }
  waveform(0, ref, brass, t, Math.max(0, ref - comp) * shift);
  waveform(258, comp, ice, t, Math.max(0, comp - ref) * shift);
}

function diagram(t) {
  const shift = glide(t, 13.27, 14.89);
  const ref = (12 - 4 * shift) * pitch, comp = 8 * pitch;
  const show = settle(t, 1, 2.02);
  text("Reference", 82, 468, 58, brass);
  mono("FRAME 12", 85, 527, 38, paper);
  text("Comparison", 82, 726, 58, ice);
  mono("FRAME 8", 85, 785, 38, paper);
  c.translate(478, 480);
  pair(t, 12, 8, shift);
  layer(show, () => {
    rect(ref - 2, -116, 4, 246, paper);
    rect(comp - 2, 128, 4, 246, paper);
    rect(comp, 127, ref - comp, 4, paper);
    layer(settle(t, 1.35, 2.16) * (1 - glide(t, 13.1, 13.62)), () => {
      const x = (ref + comp) / 2;
      rect(x - 72, 96, 144, 66, paper, 6);
      text("+4f", x, 145, 48, ink, 700, "center", true);
    });
    layer(glide(t, 14.89, 15.18), () => {
      c.beginPath();
      c.arc(comp, 129, 12, 0, Math.PI * 2);
      c.fillStyle = paper;
      c.fill();
    });
  });
}

function outcome(t, accepted) {
  const status = accepted ? "APPLIED" : "NOT APPLIED";
  const explanation = accepted
    ? "Skip four reference frames for this comparison."
    : "Trims stay unchanged. Review the offset in VSView.";
  const color = accepted ? "#bde2cc" : "#ffb49e";
  const enter = settle(t, 0.72, 1.46);
  layer(enter, () => {
    c.translate(0, 22 * (1 - enter));
    const w = mono(status, 82, 978, 54, color);
    rect(82 + w + 42, 928, 2, 60, "#ffffff54");
    text(explanation, 82 + w + 86, 976, 48, paper, 500);
  });
}

function signs(t) {
  const rows = [
    ["+4f", brass, "Skip four reference frames.", 12, 8],
    ["−4f", ice, "Skip four comparison frames.", 8, 12],
    ["+0f", paper, "A valid match. Skip nothing.", 8, 8],
  ];
  rows.forEach(([offset, color, message, ref, comp], i) => {
    const local = t - 0.22 * i;
    const enter = settle(local, 0, 0.88);
    layer(enter, () => {
      c.translate(82, 376 + 214 * i + 38 * (1 - enter));
      rect(0, -10, 1756, 1, "#ffffff3a");
      text(offset, 0, 126, 86, color, 610, "left", true);
      text(message, 226, 116, 54, paper, 540);
      c.translate(1116, 48);
      c.scale(640 / span, 0.36);
      pair(2, ref, comp, glide(local, 1.45, 2.8));
    });
  });
}

const scenes = [
  [0, "One sound, two positions.", "The sound lands four frames later in the reference. Both clips start untrimmed."],
  [5, "What if one check fails?", "Video confirms +4f, but the audio recount fails."],
  [10, "What if all checks pass?", "Automatic alignment needs video confirmation, a passing audio recount and no conflicts."],
  [17, "Read the sign.", "These examples start with two untrimmed clips. Both original files stay intact."],
];
const lesson = {
  seconds: 22,
  poster: 3.8,
  assets: {},
  paint(t) {
    backdrop();
    mono("ILLUSTRATED AUDIO", 1838, 228, 31, "#cdcac3", "right");
    const main = 1 - glide(t, 16.43, 17);
    layer(main, () => {
      rect(82, 889, 1756, 1, "#ffffff48");
      diagram(t);
    });
    scenes.forEach(([start, title, line], index) => {
      const local = t - start;
      const end = scenes[index + 1]?.[0];
      const enter = settle(local, index ? 0 : -0.5, 0.78);
      const leave = end ? glide(t, end - 0.5, end) : 0;
      layer(enter * (1 - leave), () => {
        c.translate(0, 26 * (1 - enter - leave));
        text(title, 79, 241, 88);
        text(line, 83, 316, 45, soft, 470);
        if (index === 0) {
          layer(settle(local, 1.75, 2.65), () => {
            text("Reference 12", 697, 981, 64, brass, 600, "right");
            text("−", 785, 981, 64, paper, 510, "center");
            text("Comparison 8", 865, 981, 64, ice, 600);
            mono("= +4f", 1348, 981, 64, paper);
          });
        } else if (index === 3) signs(local);
        else outcome(local, index === 2);
      });
    });
  },
};
