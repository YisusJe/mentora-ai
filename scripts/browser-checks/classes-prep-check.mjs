// The preparation of a class on the Classes screen, at 1280 and 360 px, against the demo seeded by seed_classes.py
// (a NestJS route with one class in each state): each class's status line and buttons (by accessible name), «Prepare»
// disabled while another class is being prepared, the command log, the poll (one request every 3 s for the class
// being prepared, none while the screen is hidden), what is typed in «+ Ask for a class about…» kept across two turns
// of the poll, the focus kept in the card after ▼ with the keyboard, no horizontal scroll at 360 px and no console
// errors. Prints PASS/FAIL per point and saves a screenshot per width.
// It never presses «Open in VS Code» nor «Open the terminal»: it only checks that they are there and named.
// Usage: node --experimental-websocket classes-prep-check.mjs <outDir>
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";

const [out] = process.argv.slice(2);
if (!out) throw new Error("usage: classes-prep-check.mjs <outDir>");

// The seeded classes (seed_classes.py), by state.
const PENDING = "Protect routes by role";
const PREPARING = "Validate incoming data";
const ASKING = "Queue emails with BullMQ";
const READY = "Upload files";
const FAILED = "Cache responses with Redis";
const PACKAGE = "nodemailer";
const POLL_MS = 3000;
const TYPED = "Guards with JWT";

// Installed before the page's own scripts: records every fetch (address, method, status, when) and every problem (an
// answer of 400 or more, a failed request, console.error, an exception, a resource that does not load).
const RECORDER = `(() => {
  const checks = { requests: [], problems: [] };
  window.__checks = checks;
  const original = window.fetch;
  window.fetch = async function (input, init) {
    const url = String(input instanceof Request ? input.url : input);
    const entry = { url, method: (init && init.method) || "GET", status: 0, at: performance.now() };
    checks.requests.push(entry);
    try {
      const response = await original.apply(this, arguments);
      entry.status = response.status;
      if (response.status >= 400) checks.problems.push(entry.method + " " + url + " answered " + response.status);
      return response;
    } catch (err) {
      checks.problems.push(entry.method + " " + url + " failed: " + err);
      throw err;
    }
  };
  const error = console.error;
  console.error = function (...args) {
    checks.problems.push("console.error: " + args.map(String).join(" "));
    return error.apply(this, args);
  };
  addEventListener("error", (e) => checks.problems.push("error: " + (e.message || e.target?.src || "resource")), true);
  addEventListener("unhandledrejection", (e) => checks.problems.push("rejection: " + String(e.reason)));
})();`;

// In the page: the NestJS card's classes, each with its title, its own lines (status, why…) and its controls with
// their accessible names (aria-label, else their text), whether they are disabled and, for a log, whether it is open.
function describeRoute() {
  const card = [...document.querySelectorAll("#technology-list > div")]
    .find((node) => node.querySelector("h3")?.textContent.startsWith("NestJS"));
  if (!card) return null;
  const name = (node) => node.getAttribute("aria-label") || node.textContent.trim();
  return [...card.querySelectorAll("li")].map((item) => ({
    title: item.querySelector("p").textContent.replace(/^\d+\. /, ""),
    lines: [...item.querySelectorAll(":scope > p")].map((p) => p.textContent),
    controls: [...item.querySelectorAll("button, summary, a")].map((node) => ({ tag: node.tagName, name: name(node),
      disabled: Boolean(node.disabled), open: node.tagName === "SUMMARY" ? node.parentNode.open : undefined })),
  }));
}

const results = [];
const check = (width, what, ok, detail = "") => {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"} [${width}] ${what}${detail ? ` — ${detail}` : ""}`);
};

const b = await launch({ port: 9348, args: ["--enable-unsafe-swiftshader"] });
try {
  await b.send("Page.addScriptToEvaluateOnNewDocument", { source: RECORDER });
  for (const w of [1280, 360]) {
    await b.send("Emulation.setDeviceMetricsOverride", { width: w, height: w < 600 ? 780 : 900, deviceScaleFactor: 1, mobile: w < 600 });
    await b.send("Page.navigate", { url: `${BASE_URL}/` });
    await sleep(2000);
    await b.evaluate(`document.querySelector('[data-screen="classes"]').click()`);
    await sleep(1500);
    const route = await b.evaluate(`(${describeRoute})()`);
    if (!route) {
      check(w, "the NestJS route is there (run seed_classes.py on the demo's --data-dir)", false);
      continue;
    }
    const byTitle = Object.fromEntries(route.map((cls) => [cls.title, cls]));
    const control = (title, name) => byTitle[title]?.controls.find((c) => c.name === name);
    const has = (title, name) => Boolean(control(title, name));

    // Each class's status line.
    const statusOf = (title) => byTitle[title]?.lines.find((line) =>
      /^(Preparing… |Ready · |Preparation failed: |Asks for a package: )/.test(line)) ?? null;
    check(w, "pending: no status line", byTitle[PENDING] && statusOf(PENDING) === null, statusOf(PENDING) ?? "");
    check(w, "preparing: «Preparing… <step>»", /^Preparing… \S/.test(statusOf(PREPARING) ?? ""), statusOf(PREPARING));
    check(w, "needs_approval: «Asks for a package: nodemailer»", statusOf(ASKING) === `Asks for a package: ${PACKAGE}`,
      statusOf(ASKING));
    check(w, "ready: «Ready · <folder>»", /^Ready · .+upload-files$/.test(statusOf(READY) ?? ""), statusOf(READY));
    check(w, "failed_prep: «Preparation failed: <reason>»", /^Preparation failed: \S/.test(statusOf(FAILED) ?? ""),
      statusOf(FAILED));

    // Each class's buttons, by accessible name; «Prepare» is disabled while another class is being prepared.
    const prepare = control(PENDING, `Prepare “${PENDING}”`);
    const again = control(FAILED, `Prepare again “${FAILED}”`);
    check(w, "«Prepare» and «Prepare again» are there and disabled while a class is being prepared",
      prepare?.disabled === true && again?.disabled === true, JSON.stringify({ prepare, again }));
    check(w, "the class being prepared and the ready one have no «Prepare»",
      !route.some((cls) => [PREPARING, READY, ASKING].includes(cls.title)
        && cls.controls.some((c) => c.name.startsWith("Prepare"))));
    check(w, "the package: its link, «Approve and install» and «Don't use», enabled",
      has(ASKING, PACKAGE) && control(ASKING, `Approve and install ${PACKAGE}`)?.disabled === false
        && control(ASKING, `Don't use ${PACKAGE}`)?.disabled === false);
    check(w, "ready: «Open in VS Code» and «Open the terminal», named after the class (not pressed)",
      control(READY, `Open in VS Code: “${READY}”`)?.disabled === false
        && control(READY, `Open the terminal: “${READY}”`)?.disabled === false);
    check(w, "a command log on every class but the pending one",
      [PREPARING, ASKING, READY, FAILED].every((title) => has(title, `Command log: “${title}”`))
        && !byTitle[PENDING].controls.some((c) => c.tag === "SUMMARY"));
    check(w, "«Remove» only on the pending, failed and asking classes",
      [PENDING, FAILED, ASKING].every((title) => has(title, `Remove “${title}”`))
        && ![PREPARING, READY].some((title) => byTitle[title].controls.some((c) => c.name.startsWith("Remove"))));

    // The command log opens and shows a line per command.
    await b.evaluate(`[...document.querySelectorAll("summary")].find((s) => s.getAttribute("aria-label") === "Command log: “${READY}”").click()`);
    await sleep(1000);
    const logLines = await b.evaluate(`(() => { const s = [...document.querySelectorAll("summary")].find((x) => x.getAttribute("aria-label") === "Command log: “${READY}”"); return { open: s.parentNode.open, lines: [...s.nextElementSibling.children].map((p) => p.textContent) }; })()`);
    check(w, "the ready class's command log opens with its lines", logLines.open && logLines.lines.length === 4
      && logLines.lines[0].startsWith("✓ npm ci") && logLines.lines.some((line) => line.startsWith("⏱ (cut off)"))
      && logLines.lines.some((line) => line.startsWith("✗ (refused)")), JSON.stringify(logLines.lines));

    // The poll: what he types is kept, with the focus, across two turns; one request every 3 s for the class being
    // prepared, and no other request about classes.
    await b.evaluate(`(() => { const input = document.querySelector('#technology-list input[aria-label="+ Ask for a class about…"]'); input.focus(); })()`);
    await b.send("Input.insertText", { text: TYPED });
    await b.evaluate(`window.__checks.requests.length = 0`);
    await sleep(POLL_MS * 3 + 600);
    const polled = await b.evaluate(`window.__checks.requests.filter((r) => r.url.includes("/api/classes/"))`);
    const kept = await b.evaluate(`(() => { const a = document.activeElement; return { value: a.value ?? null, label: a.getAttribute("aria-label") }; })()`);
    const preparingId = polled[0]?.url.match(/\/api\/classes\/(\d+)$/)?.[1];
    const gaps = polled.slice(1).map((r, i) => Math.round(r.at - polled[i].at));
    check(w, "the poll asks for the class being prepared every 3 s",
      polled.length >= 3 && polled.every((r) => r.url.endsWith(`/api/classes/${preparingId}`) && r.method === "GET")
        && gaps.every((gap) => gap >= POLL_MS - 100 && gap <= POLL_MS + 600),
      `${polled.length} requests, gaps ${JSON.stringify(gaps)} ms`);
    check(w, "what he typed in «+ Ask for a class about…» stays, with the focus, after two turns of the poll",
      polled.length >= 2 && kept.value === TYPED && kept.label === "+ Ask for a class about…", JSON.stringify(kept));

    // ▼ with the keyboard: the focus stays in the card, on ▲ or ▼ of that class (the first class with a log whose ▼
    // is enabled; after the move it may be the last, with ▼ disabled).
    const moved = route.find((cls) => cls.controls.some((c) => c.tag === "SUMMARY")
      && control(cls.title, `Move “${cls.title}” down`)?.disabled === false)?.title;
    await b.evaluate(`[...document.querySelectorAll("#technology-list button")].find((x) => x.getAttribute("aria-label") === "Move “${moved}” down").focus()`);
    await b.key("Enter");
    await sleep(1500);
    const focus = await b.evaluate(`(() => { const a = document.activeElement; const card = a.closest("#technology-list > div"); return { label: a.getAttribute("aria-label"), inCard: Boolean(card) && card.querySelector("h3").textContent.startsWith("NestJS"), visible: getComputedStyle(a).outlineStyle !== "none" }; })()`);
    check(w, `after ▼ with the keyboard on «${moved}», the focus stays on its ▲ or ▼`,
      focus.inCard && [`Move “${moved}” up`, `Move “${moved}” down`].includes(focus.label), JSON.stringify(focus));

    // The screenshot, no horizontal scroll at 360 px.
    const scroll = await b.evaluate(`({ scrollW: document.documentElement.scrollWidth, innerW: innerWidth })`);
    if (w === 360) check(w, "no horizontal scroll", scroll.scrollW <= scroll.innerW, JSON.stringify(scroll));
    const h = await b.evaluate(`Math.max(document.documentElement.scrollHeight, innerHeight)`);
    const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true, clip: { x: 0, y: 0, width: w, height: Math.min(h, 6000), scale: 1 } });
    writeFileSync(join(out, `classes-prep-${w}.png`), Buffer.from(img.data, "base64"));

    // With the screen hidden, the poll asks for nothing.
    await b.evaluate(`document.querySelector('[data-screen="conversation"]').click()`);
    await sleep(POLL_MS + 200); // the turn in flight sees the hidden screen and stops
    await b.evaluate(`window.__checks.requests.length = 0`);
    await sleep(POLL_MS * 2 + 600);
    const hidden = await b.evaluate(`window.__checks.requests.filter((r) => r.url.includes("/api/classes/")).length`);
    check(w, "no poll while the Classes screen is hidden", hidden === 0, `${hidden} requests`);

    // No errors: no exception, nothing in console.error, no answer of 400 or more.
    const problems = await b.evaluate(`window.__checks.problems`);
    check(w, "no console errors nor failed requests", problems.length === 0 && b.errors.length === 0,
      JSON.stringify([...problems, ...b.errors]));
  }
} finally {
  await b.close();
}
console.log(results.every(Boolean) ? "ALL PASS" : `${results.filter((ok) => !ok).length} FAIL`);
