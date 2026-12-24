// narrow, End then tap a tag at once; back on the start screen the sheet must be closed and the page free.
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);
const b = await launch({ port: 9345, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader"] });
const waitFor = async (expr, ms = 15000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(150); } return false; };
try {
  await b.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 780, deviceScaleFactor: 1, mobile: true });
  await b.send("Page.navigate", { url: BASE_URL + "/" });
  await sleep(2000);
  await b.evaluate(`document.getElementById("start-btn").click()`);
  await waitFor(`document.getElementById("log").children.length >= 1`); await sleep(400);
  await waitFor(`!document.getElementById("talk-btn").disabled`);
  const c = await b.evaluate(`(() => { const r = document.getElementById("talk-btn").getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2) }; })()`);
  await b.send("Input.dispatchMouseEvent", { type: "mousePressed", x: c.x, y: c.y, button: "left", buttons: 1, clickCount: 1 });
  await sleep(1200);
  await b.send("Input.dispatchMouseEvent", { type: "mouseReleased", x: c.x, y: c.y, button: "left", buttons: 0, clickCount: 1 });
  await waitFor(`!!document.querySelector("#log > button")`);
  // End, then tap the tag in the same task (before practice_words/ended can arrive).
  const tapped = await b.evaluate(`(() => { document.getElementById("end-btn").click(); const tag = document.querySelector("#log > button"); tag?.click(); return !!tag; })()`);
  check(tapped, "the tag was tapped right after End");
  check(await waitFor(`!document.getElementById("setup").classList.contains("hidden")`), "the start screen comes back");
  await sleep(500);
  const st = await b.evaluate(`({ sheetHidden: (() => { const s = document.getElementById("feedback-sheet"); return !s || s.hidden || s.getBoundingClientRect().height === 0; })(), overflow: document.documentElement.style.overflow, status: document.getElementById("status").textContent })`);
  check(st.sheetHidden, "the sheet is closed on the start screen");
  check(st.overflow !== "hidden", `the page is not scroll-locked (overflow=${JSON.stringify(st.overflow)})`);
  results.push("info  header status after back: " + JSON.stringify(st.status));
  await b.evaluate(`document.activeElement?.blur()`);
  await b.key("Tab");
  results.push("info  first Tab: " + await b.evaluate(`document.activeElement?.tagName`));
  if (await b.evaluate(`document.activeElement === document.body`)) await b.key("Tab"); // the starting point was the hidden tag at the end
  const focused = await b.evaluate(`document.activeElement?.tagName + "#" + (document.activeElement?.id || document.activeElement?.dataset.screen || "")`);
  check(!/^BODY/.test(focused), `Tab moves focus to a control (${focused})`);
  if (b.errors.length) check(false, "page errors: " + [...new Set(b.errors)].join(" | "));
} catch (err) { check(false, "script error: " + err.message); } finally { console.log(results.join("\n")); await b.close(); }
