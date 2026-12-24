// Keyboard focus on the start screen: presses Tab twelve times (1280 light, 360 dark), prints the focus order and
// flags any focused control without a visible outline. Usage: node --experimental-websocket focus-check.mjs <outDir>
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const [out] = process.argv.slice(2);
const b = await launch({ port: 9344, args: ["--enable-unsafe-swiftshader"] });
try {
  for (const [w, theme] of [[1280, "light"], [360, "dark"]]) {
    await b.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
    await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: w < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: w < 600 });
    await b.send("Page.navigate", { url: BASE_URL + "/" });
    await sleep(2200);
    const order = [];
    for (let i = 0; i < 12; i++) {
      await b.key("Tab");
      const d = await b.evaluate(`(() => { const a = document.activeElement; const s = getComputedStyle(a); return (a.id || a.dataset.screen || a.tagName) + (s.outlineStyle !== "none" && s.outlineWidth !== "0px" ? "" : s.boxShadow !== "none" ? " (ring)" : " NO-VISIBLE-FOCUS"); })()`);
      order.push(d);
      if (i === 2 || i === 6) { const img = await b.send("Page.captureScreenshot", { format: "png" }); writeFileSync(join(out, `focus-${w}-${theme}-${i}.png`), Buffer.from(img.data, "base64")); }
    }
    console.log(w, theme, order.join(" → "));
  }
} finally { await b.close(); }
