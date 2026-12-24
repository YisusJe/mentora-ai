// The Classes screen at 1280 and 360 px: opens it, presses Start on the first technology (1280), prints the
// screen's text and screenshots it. Usage: node --experimental-websocket classes-check.mjs <outDir>
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const [out] = process.argv.slice(2);
const b = await launch({ port: 9347, args: ["--enable-unsafe-swiftshader"] });
try {
  for (const w of [1280, 360]) {
    await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: w < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: w < 600 });
    await b.send("Page.navigate", { url: BASE_URL + "/" });
    await sleep(2000);
    await b.evaluate(`document.querySelector('[data-screen="classes"]').click()`);
    await sleep(1500);
    if (w === 1280) {
      console.log("start:", await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#tab-classes button")].find((x) => x.offsetParent !== null && /Start/.test(x.textContent)); btn?.click(); return !!btn; })()`));
      await sleep(8000);
    }
    console.log(w, "text:", JSON.stringify(await b.evaluate(`document.getElementById("tab-classes").textContent.trim().replace(/\\s+/g, " ").slice(0, 400)`)));
    console.log(w, "scrollW:", await b.evaluate(`document.documentElement.scrollWidth`), "errors:", JSON.stringify(b.errors));
    const h = await b.evaluate(`Math.max(document.documentElement.scrollHeight, innerHeight)`);
    const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: 0, y: 0, width: w, height: Math.min(h, 4000), scale: 1 } });
    writeFileSync(join(out, `classes-started-${w}.png`), Buffer.from(img.data, "base64"));
  }
} finally { await b.close(); }
