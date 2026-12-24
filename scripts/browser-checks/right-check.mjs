// the session's right column in headless Chrome with a fake microphone (English UI on the demo):
// feedback card, «Correct what I said», practice words and its panel, and the three story-round help tiers.
// MSYS_NO_PATHCONV=1 node --experimental-websocket right-check.mjs <baseUrl> <outDir> [width] [theme]
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";
const [base = "http://localhost:8001", out = "right-shots", widthArg = "1280", theme = "light"] = process.argv.slice(2);
const width = Number(widthArg);
mkdirSync(out, { recursive: true });
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);
const b = await launch({ port: 9341, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] });
const waitFor = async (expr, ms = 12000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(200); } return false; };
const shot = async (name) => {
  const h = await b.evaluate(`Math.max(document.documentElement.scrollHeight, innerHeight)`);
  const sw = await b.evaluate(`document.documentElement.scrollWidth`);
  if (sw > width) check(false, `${name}: horizontal scroll (${sw})`);
  const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: 0, y: 0, width, height: Math.min(h, 4000), scale: 1 } });
  writeFileSync(join(out, `${name}-${width}-${theme}.png`), Buffer.from(img.data, "base64"));
};
const clickText = (text, scope = "body") => b.evaluate(`(() => { const all = [...document.querySelectorAll(${JSON.stringify(scope.split(",").map((x) => x.trim() + " button").join(", "))})].filter((x) => x.offsetParent !== null && x.textContent.trim().includes(${JSON.stringify(text)})); if (!all[0]) return false; all[0].click(); return true; })()`);
const holdTalk = async () => {
  await b.evaluate(`document.getElementById("talk-btn").scrollIntoView({ block: "center" })`);
  const c = await b.evaluate(`(() => { const r = document.getElementById("talk-btn").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()`);
  await b.send("Input.dispatchMouseEvent", { type: "mousePressed", x: c.x, y: c.y, button: "left", buttons: 1, clickCount: 1 });
  await sleep(1200);
  await b.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: c.x, y: c.y, button: "left", buttons: 0, clickCount: 1 });
};
const fbText = () => `document.getElementById("feedback-list").textContent`;
try {
  await b.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
  await b.send("Emulation.setDeviceMetricsOverride", { width, height: width < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: width < 600 });
  // A. Conversation: feedback card, correction, practice words.
  await b.send("Page.navigate", { url: base + "/" });
  await sleep(2000);
  await b.evaluate(`document.getElementById("start-btn").click()`);
  await waitFor(`document.getElementById("log").children.length >= 1`, 15000);
  await sleep(500);
  await waitFor(`!document.getElementById("talk-btn").disabled`);
  await holdTalk();
  check(await waitFor(`document.getElementById("feedback-list").children.length >= 1`, 15000), "a feedback card arrives");
  await waitFor(`!document.getElementById("talk-btn").disabled`);
  await sleep(600); await shot("a1-feedback");
  check(await clickText("Correct what I said", "#feedback-list, #session-sheet, body"), "«Correct what I said» is there and opens the editor");
  await sleep(500);
  const ta = await b.evaluate(`(() => { const t = [...document.querySelectorAll("textarea")].find((x) => x.offsetParent !== null); if (!t) return false; t.value = "I have worked there for two years"; t.dispatchEvent(new Event("input", { bubbles: true })); return true; })()`);
  check(ta, "the editor has a visible text area");
  await sleep(300); await shot("a2-editor");
  check(await b.evaluate(`(() => { const all = [...document.querySelectorAll("button")].filter((x) => x.offsetParent !== null && ["Correct and get a new reply", "Correct"].includes(x.textContent.trim())); all[0]?.click(); return !!all[0]; })()`), "submit the correction");
  check(await waitFor(`${fbText()}.includes("(corrected)")`, 20000), "the card shows «(corrected)» with the corrected feedback");
  await sleep(800); await shot("a3-corrected");
  await b.evaluate(`document.getElementById("end-btn").click()`);
  const pw = await waitFor(`document.getElementById("report-box").textContent.trim().length > 10`, 6000);
  results.push("info  practice words after End: " + (pw ? "shown" : "not shown (expected in the demo: no phoneme catalog → empty list)"));
  await sleep(600); await shot("a4-practice-words");
  const opened = await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#report-box button")].find((x) => x.offsetParent !== null && /Practice|Train/.test(x.textContent)); btn?.click(); return !!btn; })()`);
  results.push("info  practice panel opened: " + opened);
  await sleep(3500); await shot("a5-practice-panel");
  results.push("info  panel buttons: " + JSON.stringify(await b.evaluate(`[...document.querySelectorAll("#report-box button")].filter((x) => x.offsetParent !== null).map((x) => x.textContent.trim()).slice(0, 12)`)));
  // B. Story rounds with each help tier (stories 1, 2, 3 have levels 1, 10, 16).
  for (const [i, tier] of [[0, "full"], [1, "cues"], [2, "none"]]) {
    await b.send("Page.navigate", { url: base + "/" });
    await sleep(2000);
    await b.evaluate(`document.querySelector('[data-screen="stories"]').click()`);
    await sleep(1500);
    const started = await b.evaluate(`(() => { const all = [...document.querySelectorAll("#tab-stories button")].filter((x) => x.offsetParent !== null && x.textContent.trim().includes("Practice")); all[${i}]?.click(); return all.length; })()`);
    check(started >= 3, `story round ${tier}: three «Practice» buttons, clicked #${i + 1}`);
    check(await waitFor(`document.getElementById("story-box").textContent.trim().length > 10`, 15000), `story round ${tier}: the help box is filled`);
    await sleep(800); await shot(`b-story-${tier}`);
    const hasShow = await b.evaluate(`[...document.querySelectorAll("button")].some((x) => x.offsetParent !== null && x.textContent.includes("Show the key points"))`);
    check(tier === "full" ? !hasShow : hasShow, `story round ${tier}: «Show the key points» ${tier === "full" ? "absent (all visible)" : "present"}`);
    if (hasShow) {
      await clickText("Show the key points");
      check(await waitFor(`document.getElementById("story-box").textContent.includes("counts for half")`, 5000), `story round ${tier}: opening the points says the round counts for half`);
      await sleep(400); await shot(`b-story-${tier}-opened`);
    }
    await b.evaluate(`document.getElementById("end-btn").click()`);
    await sleep(2500);
  }
  if (b.errors.length) check(false, "page errors: " + [...new Set(b.errors)].join(" | "));
} catch (err) { check(false, "script error: " + err.message); } finally { console.log(results.join("\n")); await b.close(); }
