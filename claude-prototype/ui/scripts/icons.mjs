// アイコン原稿を変えたときだけ npm run icons。実行用 PC には Chromium も Node.js も不要。
import { readFile, writeFile } from "node:fs/promises";
import { chromium } from "playwright";

const asset = name => new URL("../public/digger." + name, import.meta.url);
const svg = await readFile(asset("svg"), "utf8");
const sizes = [16, 20, 24, 30, 32, 36, 40, 48, 60, 64, 72, 80, 96, 128, 256];

// 通常サイズは WinForms 用の 32 bit DIB（下から BGRA、続いて 32 bit 境界の AND マスク）。
function bitmap(n, rgba) {
  const stride = Math.ceil(n / 32) * 4;
  const pixels = 4 * n * n;
  const result = Buffer.alloc(40 + pixels + n * stride);
  result.writeUInt32LE(40);
  result.writeUInt32LE(n, 4);
  result.writeUInt32LE(n * 2, 8);
  result.writeUInt16LE(1, 12);
  result.writeUInt16LE(32, 14);
  result.writeUInt32LE(pixels, 20);
  for (let y = 0; y < n; y++) {
    for (let x = 0; x < n; x++) {
      const i = ((n - y - 1) * n + x) * 4;
      const k = 40 + (y * n + x) * 4;
      result[k] = rgba[i + 2];
      result[k + 1] = rgba[i + 1];
      result[k + 2] = rgba[i];
      result[k + 3] = rgba[i + 3];
      if (!rgba[i + 3]) result[40 + pixels + y * stride + (x >> 3)] |= 128 >> (x % 8);
    }
  }
  return result;
}

const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  const render = async n => {
    const data = await page.evaluate(async ({ svg, n }) => {
      const doc = new DOMParser().parseFromString(svg, "image/svg+xml");
      // タイトルバーでは紙のすき間、影、刃の溝が 1 px 前後になる。
      if (n <= 24) doc.querySelectorAll("#paper, #shadow").forEach(el => el.remove());
      if (n <= 36) doc.querySelector("#socket").remove();
      const src = new Image();
      const side = Math.min(1024, n * 4);
      doc.documentElement.setAttribute("width", side);
      doc.documentElement.setAttribute("height", side);
      src.src = "data:image/svg+xml," + encodeURIComponent(new XMLSerializer().serializeToString(doc));
      await src.decode();
      const canvas = size => {
        const el = document.createElement("canvas");
        el.width = el.height = size;
        return el.getContext("2d");
      };
      const big = canvas(side);
      big.drawImage(src, 0, 0);
      const ctx = canvas(n);
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(big.canvas, 0, 0, n, n);
      if (n >= 256) return ctx.canvas.toDataURL().split(",")[1];
      return Array.from(ctx.getImageData(0, 0, n, n).data);
    }, { svg, n });
    return typeof data === "string" ? Buffer.from(data, "base64") : bitmap(n, data);
  };
  const directory = Buffer.alloc(6 + sizes.length * 16);
  directory.writeUInt16LE(1, 2);
  directory.writeUInt16LE(sizes.length, 4);
  const images = [];
  let offset = directory.length;
  for (const [i, size] of sizes.entries()) {
    const image = await render(size);
    const entry = 6 + i * 16;
    directory[entry] = directory[entry + 1] = size === 256 ? 0 : size;
    directory.writeUInt16LE(1, entry + 4);
    directory.writeUInt16LE(32, entry + 6);
    directory.writeUInt32LE(image.length, entry + 8);
    directory.writeUInt32LE(offset, entry + 12);
    images.push(image);
    offset += image.length;
  }
  await writeFile(asset("ico"), Buffer.concat([directory, ...images]));
  await writeFile(asset("png"), await render(512));
} finally {
  await browser.close();
}
