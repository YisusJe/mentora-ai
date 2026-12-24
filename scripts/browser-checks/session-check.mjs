// a real conversation in headless Chrome against the demo server, with Chrome's fake
// microphone. Holds #talk-btn with the mouse, then with the space bar, ends the session; screenshots each stage.
// MSYS_NO_PATHCONV=1 node --experimental-websocket session-check.mjs <baseUrl> <outDir> [width=1280] [theme=light]
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [base = "http://localhost:8001", out = "session-shots", widthArg = "1280", theme = "light", mode = "conversation"] = process.argv.slice(2);
const width = Number(widthArg);
const height = width < 600 ? 780 : 900;
mkdirSync(out, { recursive: true });
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);

const b = await launch({ port: 9336, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
  "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] });
const shot = async (name) => {
  const metrics = await b.evaluate(`({ h: Math.max(document.documentElement.scrollHeight, innerHeight), sw: document.documentElement.scrollWidth })`);
  const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true,
    clip: { x: 0, y: 0, width, height: Math.min(metrics.h, 4000), scale: 1 } });
  writeFileSync(join(out, `${mode}-${name}-${width}-${theme}.png`), Buffer.from(img.data, "base64"));
  if (metrics.sw > width) check(false, `${name}: horizontal scroll (${metrics.sw} > ${width})`);
};
const waitFor = async (expr, ms = 10000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(200); }
  return false;
};
const count = (sel) => `document.querySelectorAll(${JSON.stringify(sel)}).length`;
const visible = (sel) => `(() => { const n = document.querySelector(${JSON.stringify(sel)}); return !!n && n.offsetParent !== null; })()`;

try {
  await b.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
  await b.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2500);
  await shot("01-start");
  const go = (screen) => `(document.querySelector('[data-screen="${screen}"]'))?.click()`;
  if (mode === "conversation") {
    await b.evaluate(`document.getElementById("start-btn").click()`);
  } else if (mode === "interview" || mode === "immersion") {
    await b.evaluate(go("interview"));
    await sleep(800);
    await b.evaluate(`(() => { const c = document.getElementById("immersion"); if (c.checked !== ${mode === "immersion"}) c.click(); })()`);
    await shot("01b-interview-form");
    await b.evaluate(`document.getElementById("interview-btn").click()`);
  } else if (mode === "lesson") {
    await b.evaluate(go("lessons"));
    await sleep(1200);
    await shot("01b-lessons");
    await b.evaluate(`document.querySelector("#tab-lessons button").click()`);
  }
  check(await waitFor(visible("#talk-btn")), "Start opens the session screen with #talk-btn visible");
  check(await waitFor(`document.getElementById("log").children.length >= 1`), "the companion's first line arrives in #log");
  await sleep(800);
  await shot("02-session");
  const navState = await b.evaluate(`(() => { const nav = document.getElementById("main-nav"); return nav ? { inert: nav.inert, session: document.body.hasAttribute("data-session") } : null; })()`);
  if (navState) check(navState.inert && navState.session, `during the session the menu is inert and body[data-session] is set (${JSON.stringify(navState)})`);

  // Hold to talk with the mouse.
  const logBefore = await b.evaluate(`document.getElementById("log").children.length`);
  await b.evaluate(`document.getElementById("talk-btn").scrollIntoView({ block: "center" })`);
  const r = await b.evaluate(`(() => { const r = document.getElementById("talk-btn").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()`);
  await b.send("Input.dispatchMouseEvent", { type: "mousePressed", x: r.x, y: r.y, button: "left", buttons: 1, clickCount: 1 });
  await sleep(600);
  await shot("03-recording");
  await sleep(1000);
  await b.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: r.x, y: r.y, button: "left", buttons: 0, clickCount: 1 });
  check(await waitFor(`document.getElementById("log").children.length >= ${logBefore + 2}`, 15000), "mouse turn: my line and her reply appear in #log");
  check(await waitFor(`document.getElementById("feedback-list").children.length >= 1`, 15000), "mouse turn: a feedback card arrives in #feedback-list");
  await sleep(800);
  await shot("04-after-turn");

  // Hold the space bar (focus on the page body, not on a button).
  await b.evaluate(`document.activeElement?.blur()`);
  const logBefore2 = await b.evaluate(`document.getElementById("log").children.length`);
  const fbBefore2 = await b.evaluate(`document.getElementById("feedback-list").children.length`);
  const space = { key: " ", code: "Space", windowsVirtualKeyCode: 32 };
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space });
  await sleep(1500);
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space });
  check(await waitFor(`document.getElementById("log").children.length >= ${logBefore2 + 2}`, 15000), "space-bar turn: my line and her reply appear");
  check(await waitFor(`document.getElementById("feedback-list").children.length > ${fbBefore2}`, 15000), "space-bar turn: a second feedback card");

  // End.
  await b.evaluate(`document.getElementById("end-btn").click()`);
  await sleep(2500);
  await shot("05-ended");
  const backBtn = await b.evaluate(`[...document.querySelectorAll("button")].filter((x) => x.offsetParent !== null).map((x) => x.id || x.textContent.trim()).slice(0, 40)`);
  results.push("info  visible buttons after End: " + JSON.stringify(backBtn));
  check(await waitFor(`(() => { const setup = document.getElementById("setup"); const report = document.getElementById("report-box"); return (setup && !setup.classList.contains("hidden")) || (report && report.textContent.trim().length > 20); })()`, 20000), "End leads back to the start screen, or shows the report/result");
  results.push("info  report-box text: " + JSON.stringify((await b.evaluate(`document.getElementById("report-box")?.textContent.trim().slice(0, 160) ?? ""`))));
  if (b.errors.length) check(false, `page errors: ${[...new Set(b.errors)].join(" | ")}`);
} catch (err) {
  check(false, `script error: ${err.message}`);
} finally {
  console.log(results.join("\n"));
  await b.close();
}
