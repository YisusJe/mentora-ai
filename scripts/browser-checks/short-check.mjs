// Narrow windows of 360×600, 640 and 780 px: with a lesson card or a story's full help open in the help panel, the
// microphone must stay inside the viewport. Usage: node --experimental-websocket short-check.mjs <outDir>
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const [out] = process.argv.slice(2);
const b = await launch({ port: 9343, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader"] });
const waitFor = async (expr, ms = 15000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await b.evaluate(expr)) return true; await sleep(200); } return false; };
try {
  for (const [w, h] of [[360, 600], [360, 640], [360, 780]]) {
    for (const mode of ["lesson", "story-full"]) {
      await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile: true });
      await b.send("Page.navigate", { url: BASE_URL + "/" });
      await sleep(2000);
      if (mode === "lesson") {
        await b.evaluate(`document.querySelector('[data-screen="lessons"]').click()`); await sleep(1200);
        await b.evaluate(`document.querySelector("#tab-lessons button").click()`);
      } else {
        await b.evaluate(`document.querySelector('[data-screen="stories"]').click()`); await sleep(1500);
        await b.evaluate(`[...document.querySelectorAll("#tab-stories button")].filter((x) => x.offsetParent !== null && x.textContent.includes("Practice"))[0]?.click()`);
      }
      await waitFor(`document.getElementById("log").children.length >= 1`); await sleep(1200);
      const m = await b.evaluate(`(() => { const t = document.getElementById("talk-btn").getBoundingClientRect(); return { micBottom: Math.round(t.bottom), viewport: innerHeight, scrollY, docH: document.documentElement.scrollHeight }; })()`);
      console.log(w + "x" + h, mode, JSON.stringify(m), m.micBottom <= m.viewport ? "mic visible" : "MIC BELOW THE FOLD");
      const img = await b.send("Page.captureScreenshot", { format: "png" });
      writeFileSync(join(out, `short-${mode}-${w}x${h}.png`), Buffer.from(img.data, "base64"));
      await b.evaluate(`document.getElementById("end-btn").click()`); await sleep(2500);
    }
  }
} finally { await b.close(); }
