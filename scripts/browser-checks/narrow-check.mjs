// the narrow session layout (Task 19) in headless Chrome with a fake microphone.
// MSYS_NO_PATHCONV=1 node --experimental-websocket narrow-check.mjs <baseUrl> <outDir> [theme]
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";
const [base = "http://localhost:8001", out = "narrow-shots", theme = "light"] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);
const b = await launch({ port: 9342, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] });
const waitFor = async (expr, ms = 12000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(200); } return false; };
let width = 360;
const resize = async (w) => { width = w; await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: w < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: w < 600 }); await sleep(700); };
const shot = async (name) => {
  const sw = await b.evaluate(`document.documentElement.scrollWidth`);
  if (sw > width) check(false, `${name}: horizontal scroll (${sw} > ${width})`);
  const img = await b.send("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(out, `${name}-${width}-${theme}.png`), Buffer.from(img.data, "base64"));
};
const sheetOpen = () => b.evaluate(`(() => { const s = document.getElementById("feedback-sheet"); return !!s && !s.hidden && s.getBoundingClientRect().height > 0; })()`);
const logCount = () => b.evaluate(`document.getElementById("log").children.length`);
const recording = () => b.evaluate(`document.getElementById("talk-btn").classList.contains("is-recording")`);
const holdTalk = async () => {
  const c = await b.evaluate(`(() => { const r = document.getElementById("talk-btn").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()`);
  await b.send("Input.dispatchMouseEvent", { type: "mousePressed", x: c.x, y: c.y, button: "left", buttons: 1, clickCount: 1 });
  await sleep(1200);
  await b.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: c.x, y: c.y, button: "left", buttons: 0, clickCount: 1 });
};
const ready = async () => { await waitFor(`document.getElementById("log").children.length >= 1`, 15000); await sleep(400); await waitFor(`!document.getElementById("talk-btn").disabled`, 15000); };
const space = { key: " ", code: "Space", windowsVirtualKeyCode: 32 };
try {
  await b.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
  await resize(360);
  // 1. Conversation: tags and the sheet.
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2000);
  await b.evaluate(`document.getElementById("start-btn").click()`);
  await ready();
  await holdTalk();
  check(await waitFor(`!!document.querySelector("#log > button")`, 8000), "a tag appears under the learner bubble");
  results.push("info  tag text right away: " + JSON.stringify(await b.evaluate(`document.querySelector("#log > button")?.textContent`)));
  await ready();
  check(await waitFor(`!/Analy/.test(document.querySelector("#log > button")?.textContent ?? "")`, 15000), "the tag leaves «Analyzing…» once the feedback arrives");
  results.push("info  tag text after feedback: " + JSON.stringify(await b.evaluate(`document.querySelector("#log > button")?.textContent`)));
  await holdTalk(); await ready();
  check((await b.evaluate(`document.querySelectorAll("#log > button").length`)) === 2, "two turns, two tags");
  await shot("1-chat-tags");
  await b.evaluate(`document.querySelector("#log > button").click()`); await sleep(600);
  check(await sheetOpen(), "tapping the first tag opens the sheet");
  check((await b.evaluate(`[...document.querySelectorAll("#feedback-list > div")].filter((d) => !d.hidden).length`)) === 1, "the first turn's sheet shows exactly one card");
  await b.key("Escape"); await sleep(400);
  await b.evaluate(`document.querySelectorAll("#log > button")[1].click()`); await sleep(600);
  check(await sheetOpen(), "tapping the last tag opens the sheet");
  check((await b.evaluate(`[...document.querySelectorAll("#feedback-list > div")].filter((d) => !d.hidden).length`)) === 1, "the sheet shows exactly one card");
  await shot("2-sheet");
  // Review Focus 4: space on a focused button in the sheet presses it and does not record.
  const before = await logCount();
  const focused = await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#feedback-sheet button")].find((x) => x.offsetParent !== null && /Correct what I said/.test(x.textContent)); btn?.focus(); return document.activeElement === btn; })()`);
  check(focused, "«Correct what I said» in the sheet can take focus");
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space }); await sleep(300);
  const recWhilePressed = await recording();
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space }); await sleep(600);
  check(!recWhilePressed, "space on that button does not start recording");
  check(await b.evaluate(`!!document.querySelector("#feedback-sheet textarea")`), "space on that button opened the correction editor");
  check((await logCount()) === before, "nothing was sent");
  await shot("3-sheet-editor");
  // Space with the sheet open and focus on no button: no recording.
  check(await sheetOpen(), "the sheet is still open (the editor opened inside it)");
  await b.evaluate(`document.activeElement?.blur()`);
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space }); await sleep(300);
  check(!(await recording()), "with the sheet open the space bar never records");
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space }); await sleep(300);
  // Review Focus 2: widen with the sheet open.
  await resize(1280);
  check(!(await sheetOpen()), "widening to 1280 closes the sheet");
  const wide = await b.evaluate(`({ inColumn: !!document.querySelector("#feedback-column #feedback-list"), shown: [...document.querySelectorAll("#feedback-list > div")].filter((d) => !d.hidden).length, total: document.querySelectorAll("#feedback-list > div").length })`);
  check(wide.inColumn && wide.shown === wide.total && wide.total >= 2, `at 1280 every card is in the column (${JSON.stringify(wide)})`);
  await shot("4-wide-after-sheet");
  await resize(360);
  check((await b.evaluate(`document.querySelectorAll("#log > button").length`)) === 2, "back at 360 each bubble still has its tag");
  await b.evaluate(`document.querySelectorAll("#log > button")[1].click()`); await sleep(500);
  check(await sheetOpen(), "the second tag opens the sheet after the crossings");
  await b.key("Escape"); await sleep(400);
  check(!(await sheetOpen()), "Escape closes the sheet");
  // 2. Story round with cues: help panel, space on «Show the key points».
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2000);
  await b.evaluate(`document.querySelector('[data-screen="stories"]').click()`); await sleep(1500);
  await b.evaluate(`[...document.querySelectorAll("#tab-stories button")].filter((x) => x.offsetParent !== null && x.textContent.includes("Practice"))[1]?.click()`);
  await ready();
  check(await b.evaluate(`(() => { const p = document.getElementById("help-panel"); return !!p && !p.hidden && p.offsetParent !== null; })()`), "story round (cues): the help panel shows under the bar");
  results.push("info  help toggle expanded: " + await b.evaluate(`document.querySelector("#help-panel > button")?.getAttribute("aria-expanded")`));
  await shot("5-story-cues-help");
  const showBtn = await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#help-panel button")].find((x) => x.offsetParent !== null && x.textContent.includes("Show the key points")); btn?.focus(); return document.activeElement === btn; })()`);
  check(showBtn, "«Show the key points» in the help panel can take focus");
  const before2 = await logCount();
  await b.send("Input.dispatchKeyEvent", { type: "keyDown", text: " ", ...space }); await sleep(300);
  const rec2 = await recording();
  await b.send("Input.dispatchKeyEvent", { type: "keyUp", ...space }); await sleep(600);
  check(!rec2 && (await logCount()) === before2, "space on it does not record or send");
  check(await waitFor(`document.getElementById("help-panel").textContent.includes("counts for half")`, 4000), "space on it opened the points");
  // The help panel never covers the mic.
  const overlap = await b.evaluate(`(() => { const a = document.getElementById("help-panel").getBoundingClientRect(); const m = document.getElementById("talk-btn").getBoundingClientRect(); return a.bottom > m.top && a.top < m.bottom; })()`);
  check(!overlap, "the help panel does not cover the microphone");
  await shot("6-story-cues-opened");
  // End the round: the summary switch.
  await holdTalk(); await ready();
  await b.evaluate(`document.getElementById("end-btn").click()`);
  check(await waitFor(`!!document.getElementById("view-switch") && document.getElementById("view-switch").offsetParent !== null`, 20000), "after the result, the «Summary · Chat» switch shows");
  check(await b.evaluate(`document.getElementById("practice").dataset.view === "summary"`), "the view switched to Summary");
  await shot("7-summary");
  await b.evaluate(`document.getElementById("view-chat").click()`); await sleep(400);
  check(await b.evaluate(`document.getElementById("practice").dataset.view === "chat"`), "«Chat» goes back to the conversation");
  // 3. Interview with immersion: no visible tags until the end.
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2000);
  await b.evaluate(`document.querySelector('[data-screen="interview"]').click()`); await sleep(800);
  await b.evaluate(`(() => { const c = document.getElementById("immersion"); if (!c.checked) c.click(); })()`);
  await b.evaluate(`document.getElementById("interview-btn").click()`);
  await ready(); await holdTalk(); await ready(); await sleep(1000);
  check((await b.evaluate(`[...document.querySelectorAll("#log > button")].filter((x) => x.offsetParent !== null).length`)) === 0, "immersion: no visible tag during the interview");
  await b.evaluate(`document.getElementById("end-btn").click()`);
  await waitFor(`document.getElementById("practice").dataset.view === "summary"`, 20000);
  await b.evaluate(`document.getElementById("view-chat")?.click()`); await sleep(500);
  check((await b.evaluate(`[...document.querySelectorAll("#log > button")].filter((x) => x.offsetParent !== null).length`)) >= 1, "immersion: the tags show at the end");
  await shot("8-immersion-end");
  if (b.errors.length) check(false, "page errors: " + [...new Set(b.errors)].join(" | "));
} catch (err) { check(false, "script error: " + err.message); } finally { console.log(results.join("\n")); await b.close(); }
