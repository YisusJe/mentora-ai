// The Pronunciation screen's training panel («Train» on the first word) and the voice sample in Profile («Listen»).
// Usage: node --experimental-websocket pron-check.mjs <outDir>
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const [out] = process.argv.slice(2);
const b = await launch({ port: 9340, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream", "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] });
const requests = [];
await b.send("Network.enable");
try {
  await b.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await b.send("Page.navigate", { url: BASE_URL + "/" });
  await sleep(2000);
  await b.evaluate(`document.querySelector('[data-screen="pronunciation"]').click()`);
  await sleep(1500);
  console.log("train:", await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#tab-pronunciation button")].find((x) => x.textContent.trim() === "Train"); btn?.click(); return !!btn; })()`));
  await sleep(4000);
  console.log("panel text:", JSON.stringify(await b.evaluate(`document.getElementById("pron-train")?.textContent.trim().slice(0, 200)`)));
  const img = await b.send("Page.captureScreenshot", { format: "png" });
  writeFileSync(join(out, "pron-train-1280.png"), Buffer.from(img.data, "base64"));
  await b.evaluate(`document.getElementById("profile-btn").click()`);
  await sleep(1500);
  console.log("listen:", await b.evaluate(`(() => { const btn = [...document.querySelectorAll("#tab-profile button")].find((x) => /Listen/.test(x.textContent)); btn?.click(); return !!btn; })()`));
  await sleep(2500);
  console.log("profile status/errors:", JSON.stringify(await b.evaluate(`[...document.querySelectorAll("#tab-profile .error, #tab-profile [role=status]")].map((x) => x.textContent.trim()).filter(Boolean)`)));
  console.log("page errors:", JSON.stringify(b.errors));
} finally { await b.close(); }
