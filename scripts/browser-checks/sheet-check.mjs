// drives the gallery's bottom sheet and collapsibles in headless Chrome.
// MSYS_NO_PATHCONV=1 node --experimental-websocket sheet-check.mjs <kitUrl> <openSelector> <toggleSelector> <outDir>
import { writeFileSync, mkdirSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep } from "./cdp.mjs";

const [url, OPEN, TOGGLE, out = "sheet-shots", HANDLE = ""] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const results = [];
const check = (ok, what) => results.push(`${ok ? "PASS" : "FAIL"}  ${what}`);

const b = await launch();
try {
  const dialogOpen = () => b.evaluate(`(() => { const d = document.querySelector('[role="dialog"]');
    if (!d) return false; const s = getComputedStyle(d); const r = d.getBoundingClientRect();
    return s.display !== "none" && s.visibility !== "hidden" && !d.closest('.hidden,[hidden]') && r.height > 0 &&
      r.top < innerHeight; })()`);
  const focusInDialog = () => b.evaluate(`!!document.activeElement?.closest('[role="dialog"]')`);
  const focusIsOpener = () => b.evaluate(`document.activeElement === document.querySelector(${JSON.stringify(OPEN)})`);
  const focusDesc = () => b.evaluate(`(() => { const a = document.activeElement; return a ? a.tagName + (a.id ? "#" + a.id : "") + " " + (a.getAttribute("aria-label") ?? a.textContent ?? "").trim().slice(0, 30) : "none"; })()`);
  const openSheet = async () => {
    await b.evaluate(`document.querySelector(${JSON.stringify(OPEN)}).focus()`);
    await b.key("Enter");
    await sleep(500);
  };

  for (const theme of ["light", "dark"]) {
    await b.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-color-scheme", value: theme }] });
    for (const [w, h] of [[360, 780], [1280, 900]]) {
      await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: h, deviceScaleFactor: 1, mobile: w < 600 });
      await b.send("Page.navigate", { url });
      await sleep(2000);
      await b.evaluate(`document.querySelector(${JSON.stringify(OPEN)}).scrollIntoView({ block: "center" })`);
      const xBefore = await b.evaluate(`document.querySelector(${JSON.stringify(OPEN)}).getBoundingClientRect().left`);
      const scrollYBefore = await b.evaluate(`scrollY`);
      await openSheet();
      const xAfter = await b.evaluate(`document.querySelector(${JSON.stringify(OPEN)}).getBoundingClientRect().left`);
      const scrollYAfter = await b.evaluate(`scrollY`);
      check(xBefore === xAfter && scrollYBefore === scrollYAfter, `${w} ${theme}: the page behind stays still on open (x ${xBefore}→${xAfter}, scrollY ${scrollYBefore}→${scrollYAfter}, scrollbar ${await b.evaluate("innerWidth - document.documentElement.clientWidth")}px)`);
      const shot = await b.send("Page.captureScreenshot", { format: "png" });
      writeFileSync(join(out, `sheet-${w}-${theme}.png`), Buffer.from(shot.data, "base64"));
      if (theme === "light" && w === 360) {
        check(await dialogOpen(), "Enter on the opener opens the sheet");
        check(await focusInDialog(), `focus moves inside the sheet (${await focusDesc()})`);
        const count = await b.evaluate(`document.querySelector('[role="dialog"]').querySelectorAll('button, input, select, textarea, a[href], [tabindex]:not([tabindex="-1"])').length`);
        const seen = [];
        for (let i = 0; i < count + 2; i++) { await b.key("Tab"); seen.push(await focusInDialog()); }
        check(seen.every(Boolean), `Tab ×${count + 2} stays inside (${count} focusables)`);
        const back = [];
        for (let i = 0; i < count + 2; i++) { await b.key("Tab", { shift: true }); back.push(await focusInDialog()); }
        check(back.every(Boolean), `Shift+Tab ×${count + 2} stays inside`);
        const scrollBefore = await b.evaluate(`scrollY`);
        await b.send("Input.dispatchMouseEvent", { type: "mouseWheel", x: Math.round(w / 2), y: 40, deltaX: 0, deltaY: 400 });
        await sleep(400);
        check(await b.evaluate(`scrollY`) === scrollBefore, "the page behind does not scroll while open");
        await b.key("Escape");
        await sleep(500);
        check(!(await dialogOpen()), "Escape closes it");
        check(await focusIsOpener(), `focus returns to the opener after Escape (${await focusDesc()})`);

        await openSheet();
        await b.click(Math.round(w / 2), 15);
        await sleep(400);
        check(!(await dialogOpen()), "a tap on the backdrop closes it");
        check(await focusIsOpener(), `focus returns to the opener after the backdrop (${await focusDesc()})`);

        await openSheet();
        const top = await b.evaluate(`(() => { const d = document.querySelector('[role="dialog"]'); const handle = d.querySelector('[aria-hidden="true"]') ?? d; const r = (${JSON.stringify(HANDLE)} ? document.querySelector(${JSON.stringify(HANDLE)}) : handle).getBoundingClientRect(); return { x: Math.round(r.left + r.width / 2), y: Math.round(r.top + Math.min(r.height / 2, 10)) }; })()`);
        await b.drag(top.x, top.y, 40);
        check(await dialogOpen(), `a 40 px drag springs back (from ${top.x},${top.y})`);
        await b.drag(top.x, top.y, 140);
        check(!(await dialogOpen()), "a 140 px drag closes it");

        await openSheet();
        const closeBtn = await b.evaluate(`(() => { const d = document.querySelector('[role="dialog"]'); const btn = [...d.querySelectorAll('button')].find((x) => x.getAttribute('aria-label')); return btn ? btn.getAttribute('aria-label') : null; })()`);
        check(!!closeBtn, `the sheet has a named close button (${closeBtn})`);
        await b.evaluate(`[...document.querySelector('[role="dialog"]').querySelectorAll('button')].find((x) => x.getAttribute('aria-label')).click()`);
        await sleep(400);
        check(!(await dialogOpen()), "the close button closes it");

        const toggles = await b.evaluate(`[...document.querySelectorAll(${JSON.stringify(TOGGLE)})].map((t) => ({ expanded: t.getAttribute('aria-expanded'), controls: t.getAttribute('aria-controls') }))`);
        check(toggles.length >= 2 && toggles.every((t) => t.controls), `collapsible toggles found with aria-controls (${JSON.stringify(toggles)})`);
        const flip = await b.evaluate(`(() => { const t = document.querySelector(${JSON.stringify(TOGGLE)}); const before = t.getAttribute('aria-expanded'); const body = document.getElementById(t.getAttribute('aria-controls')); const shownBefore = body.offsetParent !== null; t.click(); const after = t.getAttribute('aria-expanded'); const shownAfter = body.offsetParent !== null; return { before, after, shownBefore, shownAfter }; })()`);
        check(flip.before !== flip.after && flip.shownBefore !== flip.shownAfter, `a toggle flips aria-expanded and the body (${JSON.stringify(flip)})`);
        check(!(await dialogOpen()), "the collapsible is not a dialog (no dialog open)");
      }
      await b.key("Escape");
      await sleep(300);
    }
  }
  const overflow = await b.evaluate(`document.documentElement.scrollWidth > innerWidth`);
  check(!overflow, "no horizontal scroll at the last width");
  if (b.errors.length) check(false, `page errors: ${[...new Set(b.errors)].join(" | ")}`);
} catch (err) {
  check(false, `script error: ${err.message}`);
} finally {
  console.log(results.join("\n"));
  await b.close();
}
