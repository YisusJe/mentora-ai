// the hold-to-talk gesture in headless Chrome with a fake microphone, on the demo server.
// MSYS_NO_PATHCONV=1 node --experimental-websocket mic-check.mjs <baseUrl> <outDir> [width]
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";
const [base = "http://localhost:8001", out = "mic-shots", widthArg = "1280"] = process.argv.slice(2);
const width = Number(widthArg);
mkdirSync(out, { recursive: true });
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);
const b = await launch({ port: 9339, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader"] });
const logCount = () => b.evaluate(`document.getElementById("log").children.length`);
const waitFor = async (expr, ms = 10000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(200); } return false; };
const mouse = (type, x, y) => b.send("Input.dispatchMouseEvent", { type, x, y, button: "left", buttons: type === "mouseReleased" ? 0 : 1, clickCount: type === "mouseMoved" ? 0 : 1 });
const center = () => b.evaluate(`(() => { const r = document.getElementById("talk-btn").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()`);
const recording = () => b.evaluate(`document.getElementById("talk-btn").classList.contains("is-recording")`);
const idleReady = () => waitFor(`!document.getElementById("talk-btn").disabled`, 15000);
const shot = async (name) => { const img = await b.send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(out, `${name}-${width}.png`), Buffer.from(img.data, "base64")); };
try {
  await b.send("Emulation.setDeviceMetricsOverride", { width, height: width < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: width < 600 });
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2000);
  await b.evaluate(`document.getElementById("start-btn").click()`);
  await waitFor(`document.getElementById("log").children.length >= 1`);
  await idleReady();
  await shot("1-session");
  // 1. hold and release sends.
  let c = await center(); let before = await logCount();
  await mouse("mousePressed", c.x, c.y); await sleep(500);
  check(await recording(), "pressing the mic adds is-recording");
  await shot("2-recording");
  await sleep(700); await mouse("mouseReleased", c.x, c.y);
  check(await waitFor(`document.getElementById("log").children.length >= ${before + 2}`, 15000), "hold and release sends a turn");
  await idleReady();
  // 2. slide left >= 80 px and release cancels.
  c = await center(); before = await logCount();
  await mouse("mousePressed", c.x, c.y); await sleep(600);
  for (let i = 1; i <= 6; i++) await mouse("mouseMoved", c.x - 20 * i, c.y);
  await sleep(200); await shot("3-cancel-armed");
  const armedText = await b.evaluate(`document.getElementById("practice").textContent`);
  await mouse("mouseReleased", c.x - 120, c.y); await sleep(2500);
  check((await logCount()) === before && !(await recording()), "slide left 120 px and release: nothing sent, button at rest");
  results.push("info  text while armed contains: " + JSON.stringify(armedText.match(/(Release|Suelta)[^·\n]{0,40}/g)));
  // 3. slide back under 80 px and release still sends.
  c = await center(); before = await logCount();
  await mouse("mousePressed", c.x, c.y); await sleep(600);
  await mouse("mouseMoved", c.x - 100, c.y); await sleep(100); await mouse("mouseMoved", c.x - 30, c.y); await sleep(500);
  await mouse("mouseReleased", c.x - 30, c.y);
  check(await waitFor(`document.getElementById("log").children.length >= ${before + 2}`, 15000), "slide left then back under 80 px: release sends");
  await idleReady();
  // 4. leaving the button while held keeps recording (pointer capture), release elsewhere sends.
  c = await center(); before = await logCount();
  await mouse("mousePressed", c.x, c.y); await sleep(400);
  await mouse("mouseMoved", c.x, 10); await sleep(600);
  check(await recording(), "moving the pointer far away while held keeps recording");
  await mouse("mouseReleased", c.x, 10);
  check(await waitFor(`document.getElementById("log").children.length >= ${before + 2}`, 15000), "releasing away from the button sends");
  await idleReady();
  // 5. space bar hold + Escape cancels.
  await b.evaluate(`document.activeElement?.blur()`); before = await logCount();
  const space = { key: " ", code: "Space", windowsVirtualKeyCode: 32 };
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space }); await sleep(700);
  check(await recording(), "space bar starts recording");
  const kbText = await b.evaluate(`document.getElementById("practice").textContent`);
  results.push("info  keyboard instruction: " + JSON.stringify(kbText.match(/(Release|Suelta)[^\n]{0,50}/g)));
  await b.key("Escape"); await sleep(300);
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space }); await sleep(2500);
  check((await logCount()) === before && !(await recording()), "Escape during a space-bar hold: nothing sent");
  // 6. space bar hold and release sends.
  before = await logCount();
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space }); await sleep(1000);
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space });
  check(await waitFor(`document.getElementById("log").children.length >= ${before + 2}`, 15000), "space bar hold and release sends");
  await idleReady(); await shot("4-after");
  if (b.errors.length) check(false, "page errors: " + [...new Set(b.errors)].join(" | "));
} catch (err) { check(false, "script error: " + err.message); } finally { console.log(results.join("\n")); await b.close(); }
