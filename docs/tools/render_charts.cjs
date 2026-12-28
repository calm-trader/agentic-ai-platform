// Draws every chart in a real browser, light and dark, desktop and phone, and looks
// for the faults a browser can see: text over text, text outside its box, an arrow
// through words. Usage: node docs/tools/render_charts.cjs <output folder> [name...]
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");

const folder = path.join(__dirname, "..", "charts");
const [out, ...only] = process.argv.slice(2);
fs.mkdirSync(out, { recursive: true });

function inspect() {
  const svg = document.querySelector("svg");
  const found = [];
  const size = svg.viewBox.baseVal;
  const texts = [...svg.querySelectorAll("text")].map((t) => {
    const b = t.getBBox();
    return { s: t.textContent, x: b.x, y: b.y + 2, r: b.x + b.width, b: b.y + b.height - 3, t };
  });
  const hit = (a, b) => a.x < b.r - 1 && b.x < a.r - 1 && a.y < b.b - 1 && b.y < a.b - 1;
  texts.forEach((a, i) => {
    if (a.x < 6 || a.r > size.width - 6 || a.b > size.height - 6) found.push(`outside card: ${a.s}`);
    if (parseFloat(a.t.getAttribute("font-size")) < 13) found.push(`too small: ${a.s}`);
    texts.slice(i + 1).forEach((b) => hit(a, b) && found.push(`text over text: ${a.s} / ${b.s}`));
    const box = a.t.dataset.in;
    if (box) {
      const [x, y, w, h] = box.split(",").map(Number);
      if (a.x < x + 3 || a.r > x + w - 3 || a.y < y + 3 || a.b > y + h - 2) found.push(`text leaves box: ${a.s}`);
    }
  });
  const shapes = [...svg.querySelectorAll("[data-shape]")].map((g) => {
    const [x, y, w, h] = g.dataset.shape.split(",").map(Number);
    return { x, y, r: x + w, b: y + h };
  });
  shapes.forEach((a, i) => {
    shapes.slice(i + 1).forEach((b) => hit(a, b) && found.push(`shapes overlap at ${b.x},${b.y}`));
    texts.forEach((t) => !t.t.dataset.in && hit(a, t) && found.push(`text over shape: ${t.s}`));
  });
  svg.querySelectorAll("[data-arrow]").forEach((p) => {
    const length = p.getTotalLength();
    for (let at = 0; at <= length; at += 3) {
      const { x, y } = p.getPointAtLength(at);
      const t = texts.find((t) => x > t.x - 1 && x < t.r + 1 && y > t.y && y < t.b);
      if (t) return found.push(`arrow through text: ${t.s}`);
      const s = shapes.find((s) => x > s.x + 3 && x < s.r - 3 && y > s.y + 3 && y < s.b - 3);
      if (s) return found.push(`arrow through shape at ${s.x},${s.y}`);
    }
  });
  return found;
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROMIUM_PATH });
  let faults = 0;
  for (const file of fs.readdirSync(folder).filter((f) => f.endsWith(".svg")).sort()) {
    const name = file.replace(".svg", "");
    if (only.length && !only.includes(name)) continue;
    const svg = fs.readFileSync(path.join(folder, file), "utf8");
    const page = await browser.newPage();
    await page.setContent(svg);
    for (const fault of await page.evaluate(inspect)) {
      faults += 1;
      console.log(`${name}: ${fault}`);
    }
    for (const [mode, colour, width] of [
      ["light", "#ffffff", 830],
      ["dark", "#0d1117", 830],
      ["phone", "#0d1117", 390],
    ]) {
      const data = Buffer.from(svg).toString("base64");
      await page.setViewportSize({ width, height: 800 });
      await page.setContent(
        `<body style="margin:0;padding:16px;background:${colour}">` +
          `<img style="max-width:100%" src="data:image/svg+xml;base64,${data}">`,
      );
      await page.waitForTimeout(40);
      await page.screenshot({ path: path.join(out, `${name}-${mode}.png`), fullPage: true });
    }
    await page.close();
  }
  await browser.close();
  console.log(faults ? `${faults} faults` : "no faults");
  process.exit(faults ? 1 : 0);
})();
