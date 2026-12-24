// The header menu at 360, 860, 900, 1100 and 1280 px: header height (also with a very long status) and the menu
// items clipped by the row (only 360 may clip: the row slides there). Run it once per interface language.
// Usage: node --experimental-websocket menu-fit.mjs
import { launch, sleep, BASE_URL } from "./cdp.mjs";
const b = await launch({ port: 9337 });
try {
  for (const w of [360, 860, 900, 1100, 1280]) {
    await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: 800, deviceScaleFactor: 1, mobile: w < 600 });
    await b.send("Page.navigate", { url: BASE_URL + "/" });
    await sleep(1800);
    const m = await b.evaluate(`(() => {
      const h = document.querySelector("#app > header"); const before = h.offsetHeight;
      document.getElementById("status").textContent = "Generando el informe de la entrevista…";
      const after = h.offsetHeight;
      const nav = document.getElementById("main-nav"); const nr = nav.getBoundingClientRect();
      const cut = [...nav.querySelectorAll("button")].filter((x) => { const r = x.getBoundingClientRect(); return r.left < nr.left - 1 || r.right > nr.right + 1; }).map((x) => x.dataset.screen);
      return { before, afterLongStatus: after, clippedItems: cut, items: nav.querySelectorAll("button").length, scrollW: document.documentElement.scrollWidth };
    })()`);
    console.log(w, JSON.stringify(m));
  }
} finally { await b.close(); }
