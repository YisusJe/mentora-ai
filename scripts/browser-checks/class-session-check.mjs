// A class with the companion, in the session screen, against the demo seeded by seed_classes.py (its ready class,
// «Upload files»: three sections with code and sources from docs.nestjs.com, and the final activity). At 1280 and 360
// px: the Classes screen, «Open the class», the panel at section 1 with its code block (above the chat, or in the help
// panel on narrow screens), «Listen» asking the server for the section's first part, «Your app» showing a line (the
// demo's Docker is fake: whatever it says), «Next» sending the section, a doubt typed and sent with Enter (with «Ask»
// on one line) and the companion's bubble with code, «End» back to the start screen, no sideways scroll of the page
// (section 1's code block has a line far wider than a phone: only the block scrolls) and no console errors. The class
// remembers its section: the second run opens where the first one left it. After her reply, and in four more windows
// (900×600, also as tall as the session is beside the companion's strip, `has-companion` emulated because the demo has
// no model; 1366×650; 1280×800; and 360×740) at section 1, after a typed doubt and after Next, the layout
// (checkLayout): the section's body keeps 96 px, nothing is drawn over anything, the microphone and the ask box are
// always whole in view, every button of the panel is visible, the log keeps its least height, «Ask» stays on one line
// and the page never scrolls sideways. From medium up, the class opens at the panel's title (her greeting does not move
// the middle), the middle then follows the chat: her reply is whole in view (window, middle and log), and Next takes it
// back to the panel's title. Prints PASS/FAIL per point and
// MEASURE lines (the heights, whether the middle scrolls, where her reply and the title are), and saves a screenshot
// per window.
//
// It never presses «Start your app», «Stop your app», «Stop the environment» nor «Open in VS Code» (in the demo they
// would only reach the fake Docker or log, but the check keeps to what it needs), and it fails if any of their
// requests is ever made.
// Usage: node --experimental-websocket class-session-check.mjs <outDir>
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { launch, sleep, BASE_URL } from "./cdp.mjs";

const [out] = process.argv.slice(2);
if (!out) throw new Error("usage: class-session-check.mjs <outDir>");
mkdirSync(out, { recursive: true });

const CLASS = "Upload files"; // seed_classes.py's ready class
const TOTAL = 3; // its sections
const DOUBT = "How do I read the file's name?";
const REPLY_CODE = "@UseGuards(AuthGuard)"; // the demo instructor's reply (tests/helpers.py) carries this code
const LOG_MIN_PX = 128; // the chat log's least height from medium up (md:min-h-32 in shell.js)
const LOG_MIN_NARROW_PX = 96; // and on narrow screens (min-h-24)
const BODY_MIN_PX = 96; // the class's body's least height above the chat (class-panel.js)
// The requests this check must never make: they would start or stop Docker, or open VS Code.
const FORBIDDEN = /\/api\/classes\/\d+\/(app\/start|app\/stop|environment\/stop|vscode|terminal)\b/;

// Installed before the page's own scripts: every fetch (address, method, status), every message the page sends over
// its WebSocket, and every problem (an answer of 400 or more, a failed request, console.error, an exception, a
// resource that does not load, an unhandled rejection).
const RECORDER = `(() => {
  const checks = { requests: [], sent: [], problems: [] };
  window.__checks = checks;
  const original = window.fetch;
  window.fetch = async function (input, init) {
    const url = String(input instanceof Request ? input.url : input);
    const entry = { url, method: (init && init.method) || "GET", status: 0 };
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
  const send = WebSocket.prototype.send;
  WebSocket.prototype.send = function (data) {
    try { checks.sent.push(JSON.parse(data)); } catch { checks.sent.push(String(data)); }
    return send.apply(this, arguments);
  };
  const error = console.error;
  console.error = function (...args) {
    checks.problems.push("console.error: " + args.map(String).join(" "));
    return error.apply(this, args);
  };
  addEventListener("error", (e) => checks.problems.push("error: " + (e.message || e.target?.src || "resource")), true);
  addEventListener("unhandledrejection", (e) => checks.problems.push("rejection: " + String(e.reason)));
})();`;

const results = [];
const check = (where, what, ok, detail = "") => {
  results.push(ok);
  console.log(`${ok ? "PASS" : "FAIL"} [${where}] ${what}${detail ? ` — ${detail}` : ""}`);
};
const measure = (where, what, value) => console.log(`MEASURE [${where}] ${what}: ${JSON.stringify(value)}`);

// Every session asks for the microphone first: Chrome's fake one, granted without asking.
const b = await launch({ port: 9349, args: ["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream",
  "--enable-unsafe-swiftshader", "--autoplay-policy=no-user-gesture-required"] });
const waitFor = async (expr, ms = 10000) => {
  const end = Date.now() + ms;
  while (Date.now() < end) {
    if (await b.evaluate(expr)) return true;
    await sleep(200);
  }
  return false;
};
// A screenshot of the whole page. Beyond the window only when the page is taller: capturing beyond it lays the page out
// again, and the chat log showed scrolled away from her last reply.
const shot = async (name, width) => {
  const { h, inner } = await b.evaluate(`({ h: document.documentElement.scrollHeight, inner: innerHeight })`);
  const img = await b.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: h > inner,
    clip: { x: 0, y: 0, width, height: Math.min(Math.max(h, inner), 6000), scale: 1 } });
  const file = join(out, `class-session-${name}.png`);
  writeFileSync(file, Buffer.from(img.data, "base64"));
  console.log(`SHOT ${file}`);
};

// In the page: where the class panel is and what it shows.
const PANEL = `(() => {
  const box = document.getElementById("class-box");
  const panel = box?.firstElementChild;
  if (!panel) return null;
  const label = panel.querySelector("[aria-live]")?.textContent ?? "";
  const body = panel.children[1];
  const pre = body?.querySelector("pre");
  const help = document.getElementById("help-panel");
  const log = document.getElementById("log");
  return { label, place: box.dataset.place,
    aboveLog: Boolean(box.parentElement && box.parentElement === log?.parentElement
      && (box.compareDocumentPosition(log) & Node.DOCUMENT_POSITION_FOLLOWING)),
    inHelp: Boolean(help?.contains(box)), shown: box.getClientRects().length > 0 && !box.closest("[hidden]"),
    subtitle: body?.querySelector("h4")?.textContent ?? "", pre: pre?.textContent ?? null,
    preScrolls: pre ? pre.scrollWidth > pre.clientWidth : false,
    sources: [...body.querySelectorAll("a")].map((a) => ({ href: a.href, rel: a.rel, target: a.target })),
    prevDisabled: document.getElementById("class-prev").disabled,
    nextDisabled: document.getElementById("class-next").disabled };
})()`;
const panel = () => b.evaluate(PANEL);
const sentOf = (type) => b.evaluate(`window.__checks.sent.filter((m) => m && m.type === ${JSON.stringify(type)})`);
const pageScroll = () => b.evaluate(`({ scrollW: document.documentElement.scrollWidth, innerW: innerWidth })`);

// Opens the class from the Classes screen, at a fresh page of the given size; returns the panel as it first shows.
async function openClass(where, width, height) {
  await b.send("Emulation.setDeviceMetricsOverride", { width, height, deviceScaleFactor: 1, mobile: width < 600 });
  await b.send("Page.navigate", { url: `${BASE_URL}/` });
  await sleep(2000);
  await b.evaluate(`document.querySelector('[data-screen="classes"]').click()`);
  const label = `Open the class: “${CLASS}”`;
  const found = await waitFor(`[...document.querySelectorAll("#technology-list button")].some((x) => x.getAttribute("aria-label") === ${JSON.stringify(label)})`);
  check(where, `the ready class has «Open the class» named after it (run seed_classes.py on the demo's --data-dir)`, found);
  if (!found) return null;
  await b.evaluate(`[...document.querySelectorAll("#technology-list button")].find((x) => x.getAttribute("aria-label") === ${JSON.stringify(label)}).click()`);
  const opened = await waitFor(`Boolean(document.getElementById("class-prev"))`);
  check(where, "«Open the class» opens the session with the class panel", opened);
  if (!opened) return null;
  const start = (await sentOf("start"))[0];
  check(where, "the session starts in the class mode with the class's id",
    start?.mode === "class" && Number.isInteger(start?.class?.id), JSON.stringify(start));
  return panel();
}

// Previous until the first section is on screen.
async function toFirstSection() {
  for (let i = 0; i < TOTAL && !(await panel()).prevDisabled; i++) {
    await b.evaluate(`document.getElementById("class-prev").click()`);
    await sleep(200);
  }
  return panel();
}

// «Your app»: a line shows (the state, or the reason it cannot say), whatever the demo's Docker answers.
async function checkYourApp(where) {
  const shown = await waitFor(`(() => {
    const toggle = document.getElementById("class-app-toggle");
    const line = toggle?.parentElement.querySelector("p")?.textContent.trim();
    const status = document.getElementById("class-box").querySelector("p.error:not(.hidden)")?.textContent.trim();
    return Boolean(line || status);
  })()`);
  const said = await b.evaluate(`(() => {
    const toggle = document.getElementById("class-app-toggle");
    return { line: toggle?.parentElement.querySelector("p")?.textContent.trim() ?? null, toggle: toggle?.textContent,
      status: document.getElementById("class-box").querySelector("p.error:not(.hidden)")?.textContent.trim() ?? null };
  })()`);
  check(where, "«Your app» shows a message (not pressed)", shown, JSON.stringify(said));
}

// The rest of a run, from the first section on screen: the code block, Listen, Your app, Next, a typed doubt, the
// screenshot and End.
async function classRun(where, width, first) {
  const narrow = width < 860;
  check(where, `the panel is at «Section 1 of ${TOTAL}» with its title`,
    first.label === `Section 1 of ${TOTAL}` && first.subtitle === "Receive one file with FileInterceptor",
    `${first.label} · ${first.subtitle}`);
  check(where, narrow ? "the panel is in the help panel, open" : "the panel is right above the chat log",
    first.shown && (narrow ? first.inHelp && first.place === "help" : first.aboveLog && first.place === "top"),
    JSON.stringify({ place: first.place, aboveLog: first.aboveLog, inHelp: first.inHelp, shown: first.shown }));
  check(where, "section 1 shows its code block, as text", first.pre?.includes("@UseInterceptors(FileInterceptor('file'))"),
    (first.pre ?? "no pre").slice(0, 60));
  check(where, "its sources are https links that open apart, without the page nor the referrer",
    first.sources.length > 0 && first.sources.every((s) => s.href.startsWith("https://docs.nestjs.com/")
      && s.rel === "noopener noreferrer" && s.target === "_blank"), JSON.stringify(first.sources));
  const scroll = await pageScroll();
  check(where, "the code block's long line scrolls inside the block, never the page",
    first.preScrolls && scroll.scrollW <= scroll.innerW, JSON.stringify({ preScrolls: first.preScrolls, ...scroll }));
  if (width === 360) measure(where, "page width with section 1's long code line", scroll);

  // Listen: the companion's voice for the section comes from the server, by section and part (the demo's voice is not
  // audio, so the browser cannot play it and the narration stops with a message: that is all the demo can show).
  const before = await b.evaluate(`window.__checks.requests.length`);
  await b.evaluate(`document.getElementById("class-listen").click()`);
  const asked = await waitFor(`window.__checks.requests.slice(${before}).some((r) => /\\/api\\/classes\\/\\d+\\/speech\\?section=0&index=0$/.test(r.url) && r.status === 200)`);
  await sleep(500);
  const listen = await b.evaluate(`document.getElementById("class-listen").textContent`);
  if (listen !== "Listen") await b.evaluate(`document.getElementById("class-listen").click()`); // it played: stop it
  check(where, "«Listen» asks the server for section 1's first part (200)", asked, `button now «${listen}»`);

  await checkYourApp(where);

  // Next: section 2 on screen and the session told.
  await b.evaluate(`document.getElementById("class-next").click()`);
  await sleep(500);
  const second = await panel();
  const sections = await sentOf("section");
  check(where, "«Next» shows section 2 and sends {type: section, index: 1}",
    second.label === `Section 2 of ${TOTAL}` && sections.at(-1)?.index === 1,
    `${second.label} · ${JSON.stringify(sections.at(-1))}`);

  // A typed doubt, sent with Enter: his bubble, the message, and her bubble with a code block.
  const ready = await waitFor(`!document.getElementById("ask-row").classList.contains("hidden") && document.getElementById("log").children.length >= 1`);
  await b.evaluate(`document.getElementById("ask-input").focus()`);
  await b.send("Input.insertText", { text: DOUBT });
  const canSend = await waitFor(`!document.getElementById("ask-send").disabled`);
  check(where, "the ask row shows in the class and «Ask» enables once she greeted and he typed", ready && canSend);
  await b.key("Enter");
  const replied = await waitFor(`[...document.querySelectorAll("#log > div.self-start")].some((n) => n.querySelector("pre")?.textContent.includes(${JSON.stringify(REPLY_CODE)}))`, 15000);
  const asks = await sentOf("ask");
  const mine = await b.evaluate(`[...document.querySelectorAll("#log > div.self-end")].some((n) => n.textContent === ${JSON.stringify(DOUBT)})`);
  check(where, "Enter sends the typed doubt and shows his bubble", asks.at(-1)?.text === DOUBT && mine,
    JSON.stringify(asks.at(-1)));
  check(where, "her reply shows its code in a code block (markdown, never HTML)", replied);
  const emptied = await b.evaluate(`document.getElementById("ask-input").value === ""`);
  check(where, "the ask box empties after sending", emptied);
  await sleep(800);
  const log = await b.evaluate(`(() => {
    const log = document.getElementById("log");
    const last = log.lastElementChild.getBoundingClientRect();
    const box = log.getBoundingClientRect();
    return { lastTop: Math.round(last.top - box.top), lastBottom: Math.round(last.bottom - box.top),
      logHeight: Math.round(box.height), atEnd: log.scrollHeight - log.clientHeight - log.scrollTop <= 2 };
  })()`);
  check(where, "the chat log is scrolled to her reply", log.atEnd, JSON.stringify(log));
  if (!narrow) await checkReplyInView(where);
  await checkLayout(where, "after the reply");
  await shot(`${width}`, width);

  // End: back to the start screen, with the session told; nothing of the class stays in view.
  await b.evaluate(`document.getElementById("end-btn").click()`);
  const ended = await waitFor(`document.getElementById("practice").classList.contains("hidden") && !document.getElementById("setup").classList.contains("hidden")`, 15000);
  const ends = await sentOf("end");
  check(where, "«End» sends end and goes back to the start screen", ended && ends.length === 1, `${ends.length} end`);
  const gone = await b.evaluate(`document.getElementById("class-box").getClientRects().length === 0`);
  check(where, "the class panel is out of view", gone);
}

// The class's layout in this window (R15, R16, R17), as it is (the page never scrolled), measured and checked:
// - the section's body is at least BODY_MIN_PX tall;
// - nothing is drawn over anything: the panel's card fits its box, and from top to bottom the session bar, the class box
//   (or, on narrow screens, the help panel that holds it), the chat log (in the middle of the column), the talk bar and
//   the ask row follow one another;
// - the microphone and the ask box (its text box and «Ask») are always whole in the window and on top (nothing covers
//   their middle), the page not scrolled: only the middle of the chat column (the panel and the log) scrolls;
// - every button of the panel is visible: from medium up, in view and on top while the middle is at its top; on narrow
//   screens, where the help panel scrolls, and from medium up when the panel's least height does not fit the middle or
//   the middle followed the chat down, once scrolled into view (and on top);
// - the chat log keeps its least height, «Ask» keeps its label on one line and the page never scrolls sideways.
const LAYOUT = `(() => {
  const $ = (id) => document.getElementById(id);
  const rect = (node) => node.getBoundingClientRect();
  const round = (value) => Math.round(value);
  const box = $("class-box");
  const card = box.firstElementChild;
  const body = card.children[1];
  const narrow = box.dataset.place === "help";
  const middle = $("chat-middle");
  const talk = $("talk-hint").parentElement;
  // Top to bottom: the session bar, the panel (the help panel on narrow screens, outside the middle), the log, the end
  // of the middle, the talk bar and the ask row.
  const gaps = narrow
    ? [rect($("help-panel")).top - rect($("session-bar")).bottom, rect(middle).top - rect($("help-panel")).bottom]
    : [rect(middle).top - rect($("session-bar")).bottom, rect($("log")).top - rect(box).bottom];
  gaps.push(rect(talk).top - rect(middle).bottom, rect($("ask-row")).top - rect(talk).bottom);
  const onTop = (node) => {
    const r = rect(node);
    if (r.width === 0 || r.top < 0 || r.bottom > innerHeight + 0.5 || r.left < 0 || r.right > innerWidth + 0.5) return false;
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    return Boolean(hit) && (hit === node || node.contains(hit));
  };
  const bars = ["talk-btn", "ask-input", "ask-send"].filter((id) => !onTop($(id)));
  const controls = [...card.querySelectorAll("button, summary")];
  const name = (node) => node.getAttribute("aria-label") || node.textContent.trim();
  const hiddenAtRest = controls.filter((node) => !onTop(node)).map(name);
  // Scrolled into view one by one (then every scroller goes back as it was).
  const scrollers = [document.scrollingElement, ...document.querySelectorAll("*")]
    .filter((node) => node.scrollTop > 0 || node.scrollHeight > node.clientHeight);
  const saved = scrollers.map((node) => [node, node.scrollTop]);
  const unreachable = controls.filter((node) => {
    node.scrollIntoView({ block: "nearest", inline: "nearest" });
    return !onTop(node);
  }).map(name);
  for (const [node, top] of saved) node.scrollTop = top;
  const range = document.createRange();
  range.selectNodeContents($("ask-send"));
  // How far the card's parts reach below the box (a part drawn over what follows), from their own boxes: the 44 px hit
  // area of a small button (an invisible ::before) may reach a little further and does not count.
  const overflow = round(Math.max(...[...card.children].filter((part) => part.getClientRects().length > 0)
    .map((part) => rect(part).bottom)) - rect(box).bottom);
  const least = Number.parseFloat(box.style.getPropertyValue("--class-min")) || Infinity;
  return { window: innerHeight, place: box.dataset.place, practice: round(rect($("practice")).height),
    middle: round(rect(middle).height), box: round(rect(box).height),
    leastHeight: box.style.getPropertyValue("--class-min") || null, overflow, cardContent: card.scrollHeight,
    body: round(rect(body).height), bodyContent: body.scrollHeight, log: round(rect($("log")).height),
    gaps: gaps.map(round), middleScrolls: middle.scrollHeight > middle.clientHeight, middleScrollTop: round(middle.scrollTop),
    // Whether the panel's least height fits the middle (if not, nothing can show all of it at once: the middle scrolls).
    leastFits: narrow ? null : rect(box).top - rect(middle).top + least <= middle.clientHeight,
    micBottom: round(rect($("talk-btn")).bottom), askBottom: round(rect($("ask-row")).bottom), barsHidden: bars,
    hiddenAtRest, unreachable, askLines: range.getClientRects().length,
    scrollW: document.documentElement.scrollWidth, innerW: innerWidth, pageScrollY: scrollY };
})()`;

async function checkLayout(where, when) {
  const m = await b.evaluate(LAYOUT);
  const narrow = m.place === "help";
  measure(where, `${when}: layout (px)`, m);
  check(where, `${when}: the section's body is at least ${BODY_MIN_PX} px`, m.body >= BODY_MIN_PX - 0.5, `${m.body} px`);
  check(where, `${when}: nothing drawn over anything (the card's parts stay in its box; session bar, `
    + `${narrow ? "help panel" : "class box"}, log, talk bar and ask row follow one another)`,
  m.overflow <= 1 && m.gaps.every((gap) => gap >= 0), JSON.stringify({ box: m.box, overflow: m.overflow, gaps: m.gaps }));
  check(where, `${when}: the microphone and the ask box are whole in the window and uncovered, the page not scrolled`,
    m.barsHidden.length === 0 && m.pageScrollY === 0,
    JSON.stringify({ hidden: m.barsHidden, micBottom: m.micBottom, askBottom: m.askBottom, window: m.window }));
  if (narrow || !m.leastFits || m.middleScrollTop > 0) {
    check(where, `${when}: every button of the panel can be scrolled into view, uncovered`
      + (narrow ? "" : " (the middle scrolls: the panel's least height does not fit it, or it follows the chat)"),
    m.unreachable.length === 0, JSON.stringify({ unreachable: m.unreachable, hiddenAtRest: m.hiddenAtRest }));
  } else {
    check(where, `${when}: every button of the panel is in view and uncovered`, m.hiddenAtRest.length === 0,
      JSON.stringify(m.hiddenAtRest));
  }
  check(where, `${when}: the chat log keeps at least ${narrow ? LOG_MIN_NARROW_PX : LOG_MIN_PX} px`,
    m.log >= (narrow ? LOG_MIN_NARROW_PX : LOG_MIN_PX), `${m.log} px`);
  check(where, `${when}: «Ask» keeps its label on one line`, m.askLines === 1, `${m.askLines} line(s)`);
  check(where, `${when}: no sideways scroll of the page`, m.scrollW <= m.innerW, `${m.scrollW} / ${m.innerW}`);
  return m;
}

// A doubt typed and sent with Enter, and her reply (the demo's has a code block) waited for.
async function askDoubt(where) {
  const replies = `[...document.querySelectorAll("#log > div.self-start")].filter((n) => n.querySelector("pre")).length`;
  const before = await b.evaluate(replies);
  await waitFor(`!document.getElementById("ask-row").classList.contains("hidden")`);
  await b.evaluate(`document.getElementById("ask-input").focus()`);
  await b.send("Input.insertText", { text: DOUBT });
  await waitFor(`!document.getElementById("ask-send").disabled`);
  await b.key("Enter");
  const replied = await waitFor(`${replies} > ${before}`, 15000);
  check(where, "a typed doubt gets her reply", replied);
  await sleep(800);
}

// Where her last reply is: whole in the window, in the visible part of the middle of the chat column and in the log's
// own visible part (R17: the middle follows the chat).
const REPLY_VIEW = `(() => {
  const rect = (node) => node.getBoundingClientRect();
  const round = (r) => [Math.round(r.top), Math.round(r.bottom)];
  const inside = (a, b) => a.top >= b.top - 0.5 && a.bottom <= b.bottom + 0.5;
  const reply = [...document.querySelectorAll("#log > div.self-start")].at(-1);
  const middle = document.getElementById("chat-middle");
  const log = document.getElementById("log");
  const r = rect(reply);
  return { reply: round(r), middle: round(rect(middle)), log: round(rect(log)), window: innerHeight,
    inWindow: r.top >= 0 && r.bottom <= innerHeight + 0.5, inMiddle: inside(r, rect(middle)), inLog: inside(r, rect(log)),
    middleScrollTop: Math.round(middle.scrollTop), logLeast: log.style.getPropertyValue("--log-min") || null };
})()`;

async function checkReplyInView(where) {
  const m = await b.evaluate(REPLY_VIEW);
  measure(where, "her reply after a typed doubt", m);
  check(where, "her reply is whole in view: in the window, in the middle's visible part and in the log's",
    m.inWindow && m.inMiddle && m.inLog, JSON.stringify(m));
}

// The class panel's title: in the window and in the middle's visible part.
const TITLE_VIEW = `(() => {
  const rect = (node) => node.getBoundingClientRect();
  const title = rect(document.querySelector("#class-box h3"));
  const middle = rect(document.getElementById("chat-middle"));
  return { title: [Math.round(title.top), Math.round(title.bottom)], middle: [Math.round(middle.top), Math.round(middle.bottom)],
    inView: title.top >= middle.top - 0.5 && title.bottom <= middle.bottom + 0.5 && title.top >= 0,
    middleScrollTop: Math.round(document.getElementById("chat-middle").scrollTop) };
})()`;

// What the page did wrong in this window: no request that starts or stops Docker or opens VS Code, no problem. The
// demo's fake Docker answers GET /app with 200; a Docker that is down would answer 503, which the panel shows: that one
// is not a problem.
async function checkClean(where) {
  const requests = await b.evaluate(`window.__checks.requests`);
  const forbidden = requests.filter((r) => FORBIDDEN.test(new URL(r.url, BASE_URL).pathname));
  check(where, "never a request that starts or stops Docker or opens VS Code", forbidden.length === 0,
    JSON.stringify(forbidden));
  const problems = (await b.evaluate(`window.__checks.problems`)).filter((p) => !/\/app answered 503$/.test(p));
  check(where, "no console errors nor failed requests", problems.length === 0 && b.errors.length === 0,
    JSON.stringify([...problems, ...b.errors]));
}

try {
  await b.send("Page.addScriptToEvaluateOnNewDocument", { source: RECORDER });
  let runs = 0;
  for (const [width, height] of [[1280, 900], [360, 780]]) {
    const where = String(width);
    const first = await openClass(where, width, height);
    if (!first) continue;
    // The first run opens where the class was left (section 1 on a fresh seed); the second, where the first left it.
    if (runs === 1) check(where, "the class opens at the section where he left it", first.label === `Section 2 of ${TOTAL}`, first.label);
    runs += 1;
    await classRun(where, width, first.label === `Section 1 of ${TOTAL}` ? first : await toFirstSection());
    await checkClean(where);
  }

  // The layout in short windows (R15, R16, R17): a medium one (the companion's strip, when she is there, stacks above the
  // session), a wide one as tall as a laptop's browser, a wide one a little taller, and a phone.
  for (const [width, height] of [[900, 600], [1366, 650], [1280, 800], [360, 740]]) {
    const where = `${width}x${height}`;
    const first = await openClass(where, width, height);
    if (!first) continue;
    // R18: her opening greeting does not move the middle: the class opens at the panel's title (from medium up).
    const greeted = await waitFor(`document.getElementById("log").children.length >= 1`);
    await sleep(500);
    const opening = await b.evaluate(TITLE_VIEW);
    measure(where, "on opening, after her greeting: the panel's title", opening);
    if (width >= 860) {
      check(where, "on opening, after her greeting, the panel's title is in view and the middle is at its top",
        greeted && opening.inView && opening.middleScrollTop === 0, JSON.stringify(opening));
    }
    if (first.label !== `Section 1 of ${TOTAL}`) await toFirstSection();
    await checkYourApp(where);
    await sleep(500);
    await checkLayout(where, "section 1");
    await shot(where, width);
    if (width >= 860 && width < 1100) {
      await b.evaluate(`document.body.classList.add("has-companion")`);
      await sleep(500);
      await checkLayout(where, "section 1, as tall as beside the companion's strip (has-companion emulated)");
      await shot(`${where}-companion`, width);
      await b.evaluate(`document.body.classList.remove("has-companion")`);
      await sleep(300);
    }
    // R17: her reply to a typed doubt is followed into view, with the bars still in view; Next takes the middle back
    // to the panel's title. On narrow screens (unchanged: the log scrolls on its own) the reply is measured only.
    await askDoubt(where);
    if (width >= 860) await checkReplyInView(where);
    else measure(where, "her reply after a typed doubt (narrow: the log scrolls on its own)", await b.evaluate(REPLY_VIEW));
    await checkLayout(where, "after her reply");
    await shot(`${where}-reply`, width);
    if (width >= 860) {
      await b.evaluate(`document.getElementById("class-next").click()`);
      await sleep(500);
      const title = await b.evaluate(TITLE_VIEW);
      measure(where, "after Next: the panel's title", title);
      check(where, "after Next the middle is back at the panel's title, in view", title.inView, JSON.stringify(title));
      await checkLayout(where, "after Next");
    }
    await b.evaluate(`document.getElementById("end-btn").click()`);
    await waitFor(`document.getElementById("practice").classList.contains("hidden")`, 15000);
    await checkClean(where);
  }
} finally {
  await b.close();
}
console.log(results.every(Boolean) ? "ALL PASS" : `${results.filter((ok) => !ok).length} FAIL`);
