// screenshots of the running app with headless Chrome, through the DevTools
// protocol. Run with: node --experimental-websocket shots.mjs <baseUrl> <outDir> [page=/] [tabs=all|a,b] [sizes]
// Writes <outDir>/<tab>-<width>-<theme>.png and prints, per shot, whether the page scrolls horizontally.
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { tmpdir } from "node:os";

const [base = "http://localhost:8001", out = "shots", path = "/", tabsArg = "all", sizesArg = "1280x900,900x800,360x780"] =
  process.argv.slice(2);
const CHROME = process.env.CHROME_PATH ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
const PORT = 9333;
const TABS = tabsArg === "all" ? ["conversation", "interview", "lessons", "stories", "pronunciation", "profile"]
  : tabsArg === "none" ? [null] : tabsArg.split(",");
const SIZES = sizesArg.split(",").map((s) => s.split("x").map(Number));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
mkdirSync(out, { recursive: true });

const profileDir = join(process.env.SHOTS_PROFILE ?? tmpdir(), "shots-chrome-profile");
const chrome = spawn(CHROME, ["--headless=new", `--remote-debugging-port=${PORT}`, `--user-data-dir=${profileDir}`,
  "--no-first-run", "--hide-scrollbars", "--mute-audio", "--enable-unsafe-swiftshader", "about:blank"], { stdio: "ignore" });

let targets;
for (let i = 0; i < 50 && !targets; i++) {
  await sleep(200);
  try { targets = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json(); } catch { /* not up yet */ }
}
const page = targets.find((t) => t.type === "page");
const closeBrowser = async () => {
  try {
    const { webSocketDebuggerUrl } = await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json();
    const b = new WebSocket(webSocketDebuggerUrl);
    await new Promise((r) => b.addEventListener("open", r, { once: true }));
    b.send(JSON.stringify({ id: 1, method: "Browser.close" }));
    await sleep(300);
  } catch { /* already gone */ }
  chrome.kill();
};
process.on("uncaughtException", async (err) => { console.error(err); await closeBrowser(); process.exit(1); });
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((r) => ws.addEventListener("open", r, { once: true }));
let next = 0;
const pending = new Map();
const events = [];
ws.addEventListener("message", (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) { pending.get(msg.id)(msg); pending.delete(msg.id); }
  else if (msg.method) events.push(msg);
});
const send = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++next;
  pending.set(id, (msg) => (msg.error ? reject(new Error(`${method}: ${msg.error.message}`)) : resolve(msg.result)));
  ws.send(JSON.stringify({ id, method, params }));
});
const evaluate = async (expression) =>
  (await send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true })).result.value;

await send("Page.enable");
await send("Runtime.enable");
await send("Network.enable");
await send("Network.setCacheDisabled", { cacheDisabled: true }); // the profile persists: never show stale CSS
const report = [];
for (const theme of ["light", "dark"]) {
  await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
  for (const [width, height] of SIZES) {
    await send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
    await send("Page.navigate", { url: base + path });
    await sleep(2500);
    for (const tab of TABS) {
      if (tab) {
        await evaluate(`(document.querySelector('[data-screen="${tab}"]') ?? document.querySelector('.tab[data-tab="${tab}"]'))?.click()`);
        await sleep(900);
      }
      const metrics = await evaluate(`({ sw: document.documentElement.scrollWidth, w: innerWidth,
        h: Math.max(document.documentElement.scrollHeight, innerHeight) })`);
      const shot = await send("Page.captureScreenshot", {
        format: "png", captureBeyondViewport: true,
        clip: { x: 0, y: 0, width, height: Math.min(metrics.h, 4000), scale: 1 } });
      const name = `${tab ?? "page"}-${width}-${theme}.png`;
      writeFileSync(join(out, name), Buffer.from(shot.data, "base64"));
      report.push(`${name}: content width ${metrics.sw} for a ${width}px window${metrics.sw > width ? "  <-- HORIZONTAL SCROLL" : ""}`);
    }
  }
}
const errors = events.filter((e) => e.method === "Runtime.exceptionThrown")
  .map((e) => e.params.exceptionDetails.exception?.description ?? e.params.exceptionDetails.text);
console.log(report.join("\n"));
if (errors.length) console.log("PAGE ERRORS:\n" + [...new Set(errors)].join("\n"));
ws.close();
await closeBrowser();
