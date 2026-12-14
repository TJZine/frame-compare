// Evaluated in the same browser context as timeline.js and one lesson.
function paintLesson(t) {
  c.save();
  lesson.paint(t);
  c.restore();
  c.save();
  mark(106, 65, 52);
  text("Frame Compare", 153, 78, 41, paper, 650);
  mono(lessonTitle, 1838, 77, 34, paper, "right");
  rect(82, 113, 1756, 1, "#ffffff36");
  c.restore();
}

function lessonFrame(t, poster = false) {
  paintLesson(t);
  return canvas.toDataURL(poster ? "image/webp" : "image/png", 0.91).split(",")[1];
}

function lessonSheet() {
  const sheet = document.createElement("canvas");
  sheet.width = 1920;
  const rows = Math.max(4, Math.ceil(lesson.seconds / 12));
  sheet.height = 360 * rows;
  const preview = sheet.getContext("2d");
  for (let i = 0; i < rows * 3; i++) {
    paintLesson((i + 0.5) * lesson.seconds / (rows * 3));
    preview.drawImage(canvas, i % 3 * 640, Math.floor(i / 3) * 360, 640, 360);
  }
  return sheet.toDataURL("image/jpeg", 0.95).split(",")[1];
}
