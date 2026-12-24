// opens the stories editor states without saving anything, and screenshots them.
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const [out, widthArg = "1280"] = process.argv.slice(2);
const width = Number(widthArg);
mkdirSync(out, { recursive: true });
const b = await launch({ port: 9338, args: ["--enable-unsafe-swiftshader"] });
const clickText = (scope, text, nth = 0) => b.evaluate(`(() => { const all = [...document.querySelectorAll(${JSON.stringify(scope)} + " button")].filter((x) => x.offsetParent !== null && x.textContent.trim().includes(${JSON.stringify(text)})); if (!all[${nth}]) return false; all[${nth}].click(); return true; })()`);
const shot = async (name) => {
  const h = await b.evaluate(`Math.max(document.documentElement.scrollHeight, innerHeight)`);
  const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: 0, y: 0, width, height: Math.min(h, 4000), scale: 1 } });
  writeFileSync(join(out, `${name}-${width}.png`), Buffer.from(img.data, "base64"));
};
try {
  await b.send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: width < 600 });
  await b.send("Page.navigate", { url: BASE_URL + "/" });
  await sleep(2000);
  await b.evaluate(`document.querySelector('[data-screen="stories"]').click()`);
  await sleep(1500);
  console.log("project form:", await clickText("#tab-stories", "+ Project"));
  await sleep(500); await shot("a-project-form");
  console.log("cancel:", await clickText("#tab-stories", "Cancel"));
  await sleep(300);
  console.log("open draft:", await clickText("#tab-stories", "Open", 1));
  await sleep(800); await shot("b-open-draft");
  console.log("close:", await clickText("#tab-stories", "Close") || await clickText("#tab-stories", "Cancel"));
  await sleep(300);
  console.log("open approved:", await clickText("#tab-stories", "Open", 0));
  await sleep(800); await shot("c-open-approved");
  console.log("errors:", JSON.stringify(b.errors));
} finally { await b.close(); }
