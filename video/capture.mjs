// Takes sharp pictures of three dashboard cards for scene 6. Reads only, clicks nothing.
//
//   DASH_URL=http://127.0.0.1:8787 node capture.mjs
//
// It leaves out the account summary, positions and orders, which show dollar amounts.
import { existsSync, mkdirSync } from "node:fs";
import puppeteer from "puppeteer-core";

const url = process.env.DASH_URL ?? "http://127.0.0.1:8787";
const chrome = [
  process.env.CHROME_PATH,
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "/usr/bin/google-chrome",
].find((p) => p && existsSync(p));

mkdirSync("assets/footage", { recursive: true });
const browser = await puppeteer.launch({ executablePath: chrome, headless: true });
try {
  const page = await browser.newPage();
  await page.setViewport({ width: 1600, height: 1400, deviceScaleFactor: 3 });
  await page.emulateMediaFeatures([{ name: "prefers-color-scheme", value: "light" }]);
  await page.goto(url, { waitUntil: "domcontentloaded", timeout: 30000 });
  await page.waitForSelector("#perf svg path", { timeout: 40000 });
  await page.waitForSelector("#signals .sig", { timeout: 20000 });
  await page.waitForFunction(() => !document.querySelector(".stale"), { timeout: 20000 });
  for (const [id, name] of [["live-h", "run"], ["sig-h", "signals"], ["perf-h", "perf"]]) {
    const card = await page.$(`section[aria-labelledby="${id}"]`);
    await card.screenshot({ path: `assets/footage/${name}.png` });
    const box = await card.boundingBox();
    console.log(name, Math.round(box.width), "x", Math.round(box.height));
  }
} finally {
  await browser.close();
}
