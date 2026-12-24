// The class panel of a class session (mode "class"): the class's title, where he is in it with Previous and Next, the
// section (its explanation, what to try and its official sources) or, after the last one, the final activity, and at
// the bottom "Listen" and "Open in VS Code". From medium up it sits above the chat; on narrow screens, in the help
// panel (layout.js moves it).
//
// "Listen": the companion reads the section part by part (its introduction, then each paragraph of its narration), with
// her voice and her lips. The text is never sent from here: the server reads it from the stored class, by section and
// part (GET /api/classes/{id}/speech). The narration is a queue with a counter: each run has its number, which
// stopNarration() moves on, so a part that arrives for an older run is dropped and never plays. While a part plays the
// next one is already being asked for. It stops when he starts talking, when he changes section, when her reply
// arrives, when the session ends or is left, and when another audio takes its place.
import { t } from "../i18n.js";
import { $, el, fetchJson, sendJson, showStatus } from "../ui.js";
import { button, iconButton } from "../components/button.js";
import { card } from "../components/card.js";
import { FOCUS_RING } from "../components/classes.js";
import { createEvalProgress, renderEvaluation, renderSolutionBox } from "../classes-review.js";
import { companionReply } from "../companion/companion.js";
import { renderMarkdown } from "../markdown.js";
import { DOC_LINK, FAILURE, HEADING, INSET, LABEL, NOTE, SECTION, TAGS, TEXT } from "../screens/frame.js";
import { state } from "./state.js";
import { playWav, stopPracticeAudio } from "./audio.js";
import { APP_POLL_MS, EVAL_POLL_MS, clampSection, isLocalAppUrl, partsOf, sectionLabel } from "./class-view.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the shared ones are in frame.js). A long
// word wraps anywhere in the panel, never pushing the page sideways (a code block keeps its lines and scrolls on its
// own). On top, the title and where he is, with Previous and Next beside them (under them when they do not fit); at the
// bottom, Listen and VS Code. Above the chat (from medium up) the panel may shrink in a short window, but only its body
// does: the title, the navigation and the rows of buttons never shrink, and the body keeps at least BODY_MIN_PX (see
// fitBox; when even that does not fit, the middle of the chat column scrolls). In the help panel it keeps its height
// (md: only), so that the help panel's body scrolls instead of squeezing it.
const PANEL = "md:min-h-0 wrap-anywhere in-data-[collapsed=false]:in-data-[questions=collapsed]:md:flex-1 "
  + "in-data-[collapsed=false]:in-data-[questions=collapsed]:md:overflow-y-auto "
  + "in-data-[collapsed=false]:in-data-[questions=collapsed]:md:overscroll-contain";
const HEAD = "flex shrink-0 flex-wrap items-start justify-between gap-2";
const HEAD_TEXT = "flex min-w-0 flex-[1_1_12rem] flex-col gap-0.5";
const NAV = "flex shrink-0 items-center gap-2";
const COLLAPSE_CHEVRON = "shrink-0 transition-transform duration-200 group-aria-expanded:rotate-180 "
  + "motion-reduce:transition-none";
// The body: above the chat it scrolls on its own, at least 6 rem (BODY_MIN_PX) and at most 45 % of the window tall. A
// body that scrolls with nothing Tab can reach is a Tab stop (the browser's rule): the focus ring.
const BODY = "flex min-w-0 flex-col gap-3 rounded-[10px] md:max-h-[45dvh] md:min-h-24 md:overflow-y-auto "
  + "in-data-[collapsed=true]:md:hidden in-data-[questions=collapsed]:md:max-h-none "
  + `in-data-[questions=collapsed]:md:flex-1 md:overscroll-contain ${FOCUS_RING}`;
const BODY_MIN_PX = 96; // md:min-h-24
const STATUS = "error hidden shrink-0 in-data-[collapsed=true]:md:hidden";
const SUBTITLE = "m-0 text-base font-semibold text-text";
const REQUIREMENTS = "m-0 list-disc space-y-1 pl-5 text-sm";
const FOOT = "flex shrink-0 flex-wrap items-center gap-2 in-data-[collapsed=true]:md:hidden";
// Live subtitles for the part the companion is speaking; hidden until narration starts and cleared on stop.
const CAPTION = "hidden m-0 max-h-28 shrink-0 overflow-y-auto rounded-[10px] border-l-2 border-accent bg-bg px-3 py-2 "
  + `text-sm text-text wrap-anywhere in-data-[collapsed=true]:md:hidden ${FOCUS_RING}`;
// The learner's app, in one row (a group named "Your app"; it wraps when the panel is narrow): its state with the link
// to it, the button that starts or stops it, "Stop the environment" and the button that shows its output, which opens
// under the row (closed at first). The output box scrolls on its own, so it is a Tab stop: the focus ring. A button
// that is busy keeps the keyboard focus (aria-disabled, never disabled), so the space bar never falls through to
// talking.
const APP_BOX = "flex shrink-0 flex-col gap-2 in-data-[collapsed=true]:md:hidden";
const APP_ROW = "flex flex-wrap items-center gap-2";
const APP_STATE = "m-0 min-w-0 flex-[1_1_12rem] text-sm text-text wrap-anywhere";
// Under the state, muted: why it could not be asked for when the panel opened (`app-note` is its hook).
const APP_NOTE = "app-note block text-xs text-muted";
const APP_LINK = `rounded-sm font-medium text-accent-strong underline underline-offset-2 ${FOCUS_RING}`;
const APP_LOG_TEXT = "m-0 max-h-48 overflow-auto whitespace-pre-wrap rounded-[10px] bg-bg p-2 text-xs text-text "
  + `wrap-anywhere ${FOCUS_RING}`;
const BUSY = "aria-disabled:cursor-not-allowed aria-disabled:opacity-50";
const REVIEW_BOX = "hidden flex min-w-0 shrink-0 flex-col gap-3 border-t border-line pt-3 in-data-[collapsed=true]:md:hidden";
const REVIEW_CONTENT = "flex min-w-0 flex-col gap-2";
const SOLUTION_BOX = "hidden flex min-w-0 flex-col gap-2";

let shown = null; // the `class` event on screen, or null
let section = 0; // the section on screen (the activity is shown.sections.length)
let nodes = null; // the panel's nodes that change: { label, prev, next, body, listen, evaluate, vscode, terminal, ... }
let appRunning = false; // whether the learner's app is running (as the server last said)
let appLog = []; // its output lines, as the server last sent them
let appPoll = null; // the timer of the next question about whether it still runs
let appPolling = false; // whether that chain of questions is on
let pollError = false; // whether the panel's status line holds a failure of the poll itself (not of an action)
let appRun = 0; // stopAppPoll() moves it on: an answer for an older run is dropped
let narrationRun = 0; // the narration's run: stopNarration() moves it on, and an older run's part never plays
let narrationAudio = null; // the part playing now
let listening = false;
let collapsed = false; // whether the class panel is folded vertically (md: and up)
let fitter = null; // the ResizeObserver that keeps the box's least height (fitBox)
let classStatus = "ready";
let evalRunning = false;
let latestEvalId = null;
let solutionFiles = null;
let solutionOpen = false;
let evalPoll = null;
let evalPolling = false;
let evalRun = 0;
let pendingVerdict = false;
let verdictRun = 0;

// Draws the panel for the `class` event, at the section he was in.
export function renderClassBox(ev) {
  stopNarration();
  shown = ev;
  section = clampSection(ev.section, ev.sections.length);
  const label = el("p", NOTE);
  label.setAttribute("aria-live", "polite"); // a screen reader hears where Previous and Next took him
  const heading = el("div", HEAD_TEXT);
  heading.append(el("h3", HEADING, ev.title), label);
  const prev = button({ label: t("class.prev"), size: "sm", id: "class-prev", onClick: () => go(-1) });
  prev.prepend(arrow("◀"));
  const next = button({ label: t("class.next"), size: "sm", id: "class-next", onClick: () => go(1) });
  next.append(arrow("▶"));
  const collapse = iconButton({ icon: "chevron-down", label: t("class.collapse"), variant: "ghost",
    id: "class-collapse", onClick: () => setCollapsed(!collapsed) });
  collapse.classList.add("group", "max-md:hidden");
  collapse.setAttribute("aria-expanded", "true");
  collapse.childNodes[0].setAttribute("class", COLLAPSE_CHEVRON);
  const nav = el("div", NAV);
  nav.append(prev, next, collapse);
  const head = el("div", HEAD);
  head.append(heading, nav);
  const body = el("div", BODY);
  const listen = button({ label: t("class.listen"), size: "sm", id: "class-listen", onClick: toggleNarration });
  const evaluate = button({ label: t("class.evaluate"), variant: "primary", size: "sm", id: "class-evaluate",
    onClick: evaluateCode });
  evaluate.classList.add(...BUSY.split(" "));
  const vscode = button({ label: t("class.open_vscode"), size: "sm", variant: "ghost", id: "class-vscode",
    onClick: openVscode });
  vscode.classList.add(...BUSY.split(" "));
  const terminal = button({ label: t("class.open_terminal"), size: "sm", variant: "ghost", id: "class-terminal",
    onClick: openTerminal });
  terminal.classList.add(...BUSY.split(" "));
  const foot = el("div", FOOT);
  foot.append(listen, evaluate, vscode, terminal);
  const caption = el("p", CAPTION);
  caption.id = "class-caption";
  caption.setAttribute("aria-live", "polite");
  const evalProgress = createEvalProgress(t);
  evalProgress.node.id = "class-eval-progress";
  const evalError = el("p", `${FAILURE} hidden`);
  const reviewContent = el("div", REVIEW_CONTENT);
  const solutionToggle = button({ label: t("class.solution_show"), size: "sm", variant: "ghost",
    id: "class-solution-toggle", onClick: toggleSolution });
  solutionToggle.classList.add(...BUSY.split(" "), "hidden", "self-start");
  solutionToggle.setAttribute("aria-expanded", "false");
  const solutionBox = el("div", SOLUTION_BOX);
  solutionBox.id = "class-solution";
  const reviewBox = el("div", REVIEW_BOX);
  reviewBox.id = "class-review";
  reviewBox.append(evalProgress.node, evalError, reviewContent, solutionToggle, solutionBox);
  const status = el("p", STATUS);
  const panel = card();
  nodes = { label, prev, next, collapse, body, listen, evaluate, vscode, terminal, caption,
    reviewBox, evalProgress, evalError, reviewContent, solutionToggle, solutionBox, status, panel, app: null };
  panel.classList.add(...PANEL.split(" "));
  panel.append(head, body);
  if (ev.has_app === true) {
    nodes.app = buildApp();
    panel.append(nodes.app.box);
  }
  panel.append(foot, caption, reviewBox, status);
  $("class-box").replaceChildren(panel);
  classStatus = ev.status ?? "ready";
  evalRunning = ev.eval_status === "running";
  latestEvalId = null;
  solutionFiles = null;
  solutionOpen = false;
  pendingVerdict = false;
  applyEvalProgress({ eval_status: ev.eval_status, eval_step: ev.eval_step, eval_stage: ev.eval_stage, eval_error: ev.eval_error });
  setCollapsed(false);
  showSection();
  watchBox(panel);
  if (nodes.app) refreshApp({ first: true });
  refreshEvaluation();
}

function setCollapsed(value) {
  collapsed = Boolean(value);
  $("class-box").dataset.collapsed = collapsed ? "true" : "false";
  if (!nodes) return;
  const label = t(collapsed ? "class.expand" : "class.collapse");
  nodes.collapse.setAttribute("aria-expanded", String(!collapsed));
  nodes.collapse.setAttribute("aria-label", label);
  nodes.collapse.setAttribute("title", label);
  fitBox(nodes.panel);
}

// Stops the companion reading: the part playing stops, and a part still on its way never plays.
export function stopNarration() {
  const audio = endNarration();
  if (audio) silence(audio);
}

// A new session, or none: the panel empties and nothing reads.
export function resetClass() {
  stopNarration();
  stopAppPoll();
  stopEvalPoll();
  verdictRun += 1;
  appRunning = false;
  appLog = [];
  pollError = false;
  shown = null;
  nodes = null;
  section = 0;
  listening = false;
  collapsed = false;
  classStatus = "ready";
  evalRunning = false;
  latestEvalId = null;
  solutionFiles = null;
  solutionOpen = false;
  pendingVerdict = false;
  fitter?.disconnect();
  fitter = null;
  delete $("class-box").dataset.collapsed;
  $("class-box").style.removeProperty(BOX_MIN_VAR);
  $("log").style.removeProperty("--log-min"); // the height chat.js's followChat gave the log in the class
  $("class-box").replaceChildren();
}

// Above the chat (from medium up) the box may shrink in a short window, but never below what its fixed parts take (the
// title and the navigation, "Your app", Listen and VS Code, the status line) plus BODY_MIN_PX of body: that is its
// least height, kept here in BOX_MIN_VAR as they change size (a row that wraps, a status that shows, crossing a
// breakpoint), and shell.js's CLASS_BOX uses it from medium up. CSS cannot say it: the box's own least height would be
// its whole content. When even that does not fit, the middle of the chat column scrolls (shell.js's MIDDLE), and the
// talk bar and the ask row stay in view. In the help panel the box has no least height: that panel scrolls.
const BOX_MIN_VAR = "--class-min";

function watchBox(panel) {
  fitter?.disconnect();
  fitter = new ResizeObserver(() => fitBox(panel));
  for (const part of panel.children) if (part !== nodes.body) fitter.observe(part);
  fitBox(panel);
}

function fitBox(panel) {
  const box = $("class-box");
  if (!nodes || panel.parentNode !== box) return; // a panel of an earlier class
  if (collapsed) {
    box.style.removeProperty(BOX_MIN_VAR);
    return;
  }
  const style = window.getComputedStyle(panel);
  const px = (value) => Number.parseFloat(value) || 0;
  const parts = [...panel.children].filter((part) => part !== nodes.body && part.getClientRects().length > 0);
  const fixed = parts.reduce((sum, part) => sum + part.getBoundingClientRect().height, 0)
    + px(style.rowGap) * parts.length + px(style.paddingTop) + px(style.paddingBottom);
  box.style.setProperty(BOX_MIN_VAR, `${Math.ceil(fixed + BODY_MIN_PX)}px`);
}

// An arrow beside a button's label, which a screen reader does not read.
function arrow(text) {
  const node = el("span", "", text);
  node.setAttribute("aria-hidden", "true");
  return node;
}

// Previous (-1) and Next (+1): the narration stops, the session hears where he is, and entering the activity from the
// last section reads its brief by itself.
function go(delta) {
  if (!shown) return;
  const total = shown.sections.length;
  const to = clampSection(section + delta, total);
  if (to === section) return;
  stopNarration();
  section = to;
  showSection();
  if (state.ws && state.sessionOpen && !state.finished) state.ws.send(JSON.stringify({ type: "section", index: to }));
  if (delta > 0 && to === total) startNarration();
}

function showSection() {
  const total = shown.sections.length;
  const { label, prev, next, body } = nodes;
  const focused = document.activeElement;
  label.textContent = sectionLabel(t, section, total);
  prev.disabled = section === 0;
  next.disabled = section === total;
  body.replaceChildren(...(section === total ? activityNodes(shown.activity) : sectionNodes(shown.sections[section])));
  body.scrollTop = 0;
  // From medium up the middle of the chat column follows the chat (chat.js's followChat): a new section takes it back
  // to the top of the panel, its title in view.
  $("chat-middle").scrollTop = 0;
  // The button that took him to the first section or to the activity is off now: the focus goes to the other one, so
  // it is never dropped to the page (where the space bar would talk).
  if (focused === prev && prev.disabled) next.focus();
  if (focused === next && next.disabled) prev.focus();
}

// A part of the panel under its small heading.
function part(title, ...children) {
  const node = el("div", SECTION);
  node.append(el("h4", LABEL, title), ...children);
  return node;
}

function sectionNodes(s) {
  const content = [el("h4", SUBTITLE, s.title), ...renderMarkdown(s.body)];
  if (s.try_it) {
    const note = el("p", TEXT);
    note.append(el("strong", "font-semibold", t("class.try_it")), ` ${s.try_it}`);
    const inset = el("div", INSET);
    inset.append(note);
    content.push(inset);
  }
  const sources = Array.isArray(s.sources) ? s.sources : [];
  if (sources.length) {
    const row = el("div", TAGS);
    row.append(...sources.map(sourceLink));
    content.push(part(t("class.sources"), row));
  }
  return content;
}

// An official page the section used: a link that opens it in a new tab without giving it the page nor the referrer
// (as on the classes screen); an address that is not https shows as text.
function sourceLink(source) {
  const url = String(source.url ?? "");
  const title = String(source.title || url);
  if (!url.startsWith("https://")) return el("span", NOTE, title === url ? url : `${title} (${url})`);
  const link = el("a", DOC_LINK, title);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function activityNodes(activity) {
  const content = [el("h4", SUBTITLE, activity.title), ...renderMarkdown(activity.brief)];
  const requirements = Array.isArray(activity.requirements) ? activity.requirements : [];
  if (requirements.length) {
    const list = el("ul", REQUIREMENTS);
    for (const requirement of requirements) list.append(el("li", "", requirement));
    content.push(part(t("class.requirements"), list));
  }
  return content;
}

// --- The narration ---

function setListening(on) {
  listening = on;
  if (nodes) nodes.listen.textContent = on ? t("class.stop_listening") : t("class.listen");
}

function toggleNarration() {
  if (listening) stopNarration();
  else startNarration();
}

function setCaption(text) {
  if (!nodes) return;
  const line = String(text ?? "").trim();
  nodes.caption.textContent = line;
  nodes.caption.classList.toggle("hidden", !line);
  nodes.caption.scrollTop = 0;
}

// Moves the run on and forgets the part playing (returned, to be silenced by whoever asks for it).
function endNarration() {
  narrationRun += 1;
  const audio = narrationAudio;
  narrationAudio = null;
  setListening(false);
  setCaption("");
  return audio;
}

function silence(audio) {
  if (state.practiceAudio === audio) stopPracticeAudio(); // pauses it and frees it
  else audio.pause();
}

function speechUrl(classId, at, index) {
  return `/api/classes/${classId}/speech?section=${at}&index=${index}`;
}

// Asks for a part. One asked for ahead and never played (the narration stopped first) may fail unheard.
function askPart(classId, at, index) {
  const pending = fetchJson(speechUrl(classId, at, index));
  pending.catch(() => {});
  return pending;
}

// Reads the section on screen from its first part. `mark`: the practice audio's request count when it started; if
// anything else plays (or stops) an audio before the next part plays, the narration gives way.
function startNarration() {
  // His voice is being recorded (or about to be): she says nothing, or hers would go into his doubt.
  if (!shown || state.recording || state.wantRecording) return;
  verdictRun += 1;
  stopNarration();
  setListening(true);
  showStatus(nodes.status, "");
  const classId = shown.class_id;
  playPart({ run: narrationRun, classId, at: section, index: 0, parts: partsOf(shown, section),
    pending: askPart(classId, section, 0), mark: state.practiceAudioRequest });
}

async function playPart(step) {
  const { run, classId, at, index, parts, pending, mark } = step;
  let speech;
  try {
    speech = await pending;
  } catch (err) {
    failNarration(run, err);
    return;
  }
  if (run !== narrationRun) return; // stopped (or started again) while it was on its way: it never plays
  if (state.practiceAudioRequest !== mark) {
    stopNarration(); // another audio played meanwhile: it is not cut off
    return;
  }
  const next = index + 1 < parts ? askPart(classId, at, index + 1) : null;
  let audio;
  try {
    audio = await playWav(speech.audio_b64, { visemes: speech.visemes });
  } catch (err) {
    failNarration(run, err);
    return;
  }
  if (!audio) return; // playWav gives nothing only for an /api/ address another audio overtook, never for base64
  if (run !== narrationRun) {
    silence(audio); // stopped while it was starting
    return;
  }
  const playing = state.practiceAudioRequest;
  narrationAudio = audio;
  setCaption(speech.text);
  // Paused by something else (another audio took its place): the narration ends. A part that plays to its end fires
  // "pause" too, with `ended` already true.
  audio.addEventListener("pause", () => {
    if (run === narrationRun && !audio.ended) endNarration();
  });
  audio.addEventListener("ended", () => {
    if (run !== narrationRun) return;
    narrationAudio = null;
    if (next) playPart({ run, classId, at, index: index + 1, parts, pending: next, mark: playing });
    else endNarration();
  });
}

function failNarration(run, err) {
  if (run !== narrationRun) return;
  stopNarration();
  if (nodes) showStatus(nodes.status, t("session.play_failed", { message: err.message }));
}

// --- VS Code ---

// Runs a request of a button of the panel: one at a time, with the reason of a failure in the panel's status line. The
// button is aria-disabled meanwhile, never disabled, so the keyboard focus stays on it.
async function guarded(control, request) {
  if (control.getAttribute("aria-disabled") === "true") return;
  const own = nodes;
  control.setAttribute("aria-disabled", "true");
  showStatus(own.status, "");
  pollError = false; // whatever the line shows from now on is the action's
  try {
    await request(own);
  } catch (err) {
    showStatus(own.status, err.message);
  } finally {
    control.removeAttribute("aria-disabled");
  }
}

// The same as the classes screen's: VS Code opens on the class's folder. Its failure shows in the panel.
function openVscode() {
  if (!shown) return Promise.resolve();
  const classId = shown.class_id;
  return guarded(nodes.vscode, () => sendJson(`/api/classes/${classId}/vscode`, "POST"));
}

// Opens the class's container terminal (same as the classes screen's); failures show in the panel.
function openTerminal() {
  if (!shown) return Promise.resolve();
  const classId = shown.class_id;
  return guarded(nodes.terminal, () => sendJson(`/api/classes/${classId}/terminal`, "POST"));
}

// --- The learner's app (only a class that has one) ---

function buildApp() {
  const line = el("p", APP_STATE);
  const toggle = button({ label: t("class.app_start"), size: "sm", id: "class-app-toggle", onClick: toggleApp });
  const envStop = button({ label: t("class.env_stop"), size: "sm", variant: "ghost", id: "class-env-stop",
    onClick: stopEnvironment });
  toggle.classList.add(...BUSY.split(" "));
  envStop.classList.add(...BUSY.split(" "));
  const output = el("pre", APP_LOG_TEXT);
  output.id = "class-app-log";
  output.tabIndex = 0;
  output.hidden = true;
  const showOutput = button({ label: t("class.app_output"), size: "sm", variant: "ghost", id: "class-app-output",
    onClick: () => setOutputOpen(output.hidden) });
  showOutput.setAttribute("aria-controls", "class-app-log");
  showOutput.setAttribute("aria-expanded", "false");
  const row = el("div", APP_ROW);
  row.setAttribute("role", "group");
  row.setAttribute("aria-label", t("class.your_app"));
  row.append(line, toggle, envStop, showOutput);
  const box = el("div", APP_BOX);
  box.append(row, output);
  return { box, line, toggle, envStop, output, showOutput };
}

// Shows or hides the app's output under its row.
function setOutputOpen(open) {
  const app = nodes?.app;
  if (!app) return;
  app.output.hidden = !open;
  app.showOutput.setAttribute("aria-expanded", String(open));
}

// Shows the app as the server described it ({running, url, log}): its state with the link to it (only an address on
// this computer is a link), the button that starts or stops it and its output as text. A running app is polled.
function applyApp({ running, url, log }) {
  const app = nodes?.app;
  if (!app) return;
  appRunning = running === true;
  appLog = Array.isArray(log) ? log.map(String) : [];
  app.line.replaceChildren();
  if (appRunning) {
    const address = String(url ?? shown.app_url ?? "");
    app.line.append(`${t("class.app_running")} `);
    if (isLocalAppUrl(address)) {
      const link = el("a", APP_LINK, address);
      link.href = address;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      app.line.append(link);
    } else {
      app.line.append(address);
    }
  } else {
    app.line.append(t("class.app_stopped"));
  }
  app.toggle.textContent = appRunning ? t("class.app_stop") : t("class.app_start");
  app.output.textContent = appLog.join("\n");
  if (appRunning) startAppPoll();
  else stopAppPoll();
}

// What the server says about the app now. An answer that arrives after the session ended, or for another panel, is
// dropped. `first`: the panel's own question when it opens, which he did not ask for: if it fails (Docker stopped, the
// class's environment files gone), the row says the app is stopped, with the reason as a muted note under it, and the
// panel's status line stays for what fails when he acts and for a poll of a running app.
async function refreshApp({ first = false } = {}) {
  const own = nodes;
  const run = appRun;
  if (!own?.app || !shown) return;
  try {
    const data = await fetchJson(`/api/classes/${shown.class_id}/app`);
    if (nodes !== own || run !== appRun) return;
    if (pollError) { // a failure of an earlier poll: the app answers again, so it goes (an action's error stays)
      showStatus(own.status, "");
      pollError = false;
    }
    applyApp(data);
  } catch (err) {
    if (nodes !== own || run !== appRun) return;
    if (first) {
      own.app.line.replaceChildren(t("class.app_stopped"), el("span", APP_NOTE, err.message));
      return;
    }
    showStatus(own.status, err.message);
    pollError = true;
  }
}

// While the class goes on and the app runs, the panel asks about it APP_POLL_MS after each answer: never two requests
// at once, and a slow answer is never overtaken by an older one. The `class` event comes before `session`, so the
// panel's first answer may say the app runs before the session is open: the poll starts all the same. Without a
// connection it stops (End, or leaving the session, stops it too).
function startAppPoll() {
  if (appPolling || state.finished || !state.ws) return;
  appPolling = true;
  scheduleAppPoll(appRun);
}

function scheduleAppPoll(run) {
  appPoll = setTimeout(async () => {
    appPoll = null;
    if (run !== appRun) return;
    if (state.finished || !state.ws) {
      stopAppPoll();
      return;
    }
    await refreshApp();
    if (run === appRun && appPolling) scheduleAppPoll(run);
  }, APP_POLL_MS);
}

// Called when the session ends or is left, and when the app stops.
export function stopAppPoll() {
  appRun += 1;
  if (appPoll !== null) clearTimeout(appPoll);
  appPoll = null;
  appPolling = false;
}

function toggleApp() {
  if (!shown || !nodes?.app) return Promise.resolve();
  const classId = shown.class_id;
  const action = appRunning ? "stop" : "start";
  return guarded(nodes.app.toggle, async (own) => {
    const data = await sendJson(`/api/classes/${classId}/app/${action}`, "POST");
    if (nodes === own) applyApp(data);
  });
}

// The class's environment stops (and with it the app).
function stopEnvironment() {
  if (!shown || !nodes?.app) return Promise.resolve();
  const classId = shown.class_id;
  return guarded(nodes.app.envStop, async (own) => {
    await sendJson(`/api/classes/${classId}/environment/stop`, "POST");
    if (nodes === own) applyApp({ running: false, url: null, log: appLog });
  });
}

// --- Code evaluation, spoken verdict and reference solution (C1d) ---

function syncReviewVisibility() {
  if (!nodes) return;
  const hasContent = !nodes.evalProgress.node.classList.contains("hidden")
    || !nodes.evalError.classList.contains("hidden")
    || nodes.reviewContent.childNodes.length > 0
    || !nodes.solutionToggle.classList.contains("hidden");
  nodes.reviewBox.classList.toggle("hidden", !hasContent);
}

function applyEvalProgress({ eval_status: evalStatus, eval_step: evalStep, eval_stage: evalStage, eval_error: evalError, commands }) {
  if (!nodes) return;
  evalRunning = evalStatus === "running";
  if (evalRunning) nodes.evaluate.setAttribute("aria-disabled", "true");
  else nodes.evaluate.removeAttribute("aria-disabled");
  nodes.evalProgress.update({ running: evalRunning, step: evalStep, stage: evalStage, commands });
  const failedText = evalStatus === "failed" && evalError ? evalError : "";
  nodes.evalError.textContent = failedText;
  nodes.evalError.classList.toggle("hidden", !failedText);
  syncReviewVisibility();
}

function applyEvaluationDetail(detail) {
  if (!nodes || !detail) return;
  classStatus = detail.status ?? classStatus;
  applyEvalProgress(detail);
  const list = Array.isArray(detail.evaluations) ? detail.evaluations : [];
  const latest = list[0] ?? null;
  if (latest) {
    latestEvalId = latest.id;
    if (latest.review) nodes.reviewContent.replaceChildren(renderEvaluation(latest, t));
  }
  const unlocked = classStatus === "passed";
  nodes.solutionToggle.classList.toggle("hidden", !unlocked);
  if (!unlocked) {
    solutionOpen = false;
    nodes.solutionBox.classList.add("hidden");
    nodes.solutionToggle.setAttribute("aria-expanded", "false");
    nodes.solutionToggle.textContent = t("class.solution_show");
  }
  syncReviewVisibility();
  if (evalRunning) startEvalPoll();
  else stopEvalPoll();
}

async function evaluateCode() {
  if (!shown || !nodes) return;
  const classId = shown.class_id;
  await guarded(nodes.evaluate, async (own) => {
    const detail = await sendJson(`/api/classes/${classId}/evaluate`, "POST");
    if (nodes !== own) return;
    pendingVerdict = true;
    applyEvaluationDetail(detail);
  });
}

async function refreshEvaluation() {
  const own = nodes;
  const run = evalRun;
  if (!own || !shown) return;
  const classId = shown.class_id;
  const prevEvalId = latestEvalId;
  let detail;
  try {
    detail = await fetchJson(`/api/classes/${classId}`);
  } catch {
    return;
  }
  if (nodes !== own || run !== evalRun || shown?.class_id !== classId) return;
  applyEvaluationDetail(detail);
  const finishedNew = !evalRunning && pendingVerdict && latestEvalId !== null && latestEvalId !== prevEvalId;
  if (finishedNew) {
    pendingVerdict = false;
    playVerdictSpeech(classId, latestEvalId);
  } else if (!evalRunning && detail.eval_status === "failed") {
    pendingVerdict = false;
  }
}

async function playVerdictSpeech(classId, evaluationId) {
  if (!nodes || shown?.class_id !== classId || state.recording || state.wantRecording) return;
  const run = ++verdictRun;
  let speech;
  try {
    speech = await fetchJson(`/api/classes/${classId}/evaluations/${evaluationId}/speech`);
  } catch (err) {
    if (nodes && shown?.class_id === classId) showStatus(nodes.status, err.message);
    return;
  }
  if (!nodes || shown?.class_id !== classId || run !== verdictRun) return;
  if (speech.face) companionReply({ face: speech.face });
  stopNarration();
  let audio;
  try {
    audio = await playWav(speech.audio_b64, { visemes: speech.visemes });
  } catch (err) {
    if (nodes && shown?.class_id === classId) showStatus(nodes.status, t("session.play_failed", { message: err.message }));
    return;
  }
  if (!audio) return;
  if (!nodes || shown?.class_id !== classId || run !== verdictRun) {
    silence(audio);
    return;
  }
  setCaption(speech.text);
  const clearIfMine = () => {
    if (run === verdictRun && !listening) setCaption("");
  };
  audio.addEventListener("pause", () => { if (!audio.ended) clearIfMine(); });
  audio.addEventListener("ended", clearIfMine);
}

async function toggleSolution() {
  if (!shown || !nodes) return;
  if (solutionOpen) {
    solutionOpen = false;
    nodes.solutionBox.classList.add("hidden");
    nodes.solutionToggle.setAttribute("aria-expanded", "false");
    nodes.solutionToggle.textContent = t("class.solution_show");
    return;
  }
  if (!solutionFiles) {
    const classId = shown.class_id;
    await guarded(nodes.solutionToggle, async (own) => {
      const data = await fetchJson(`/api/classes/${classId}/solution`);
      if (nodes !== own) return;
      solutionFiles = data.files ?? [];
    });
    if (!solutionFiles) return;
  }
  nodes.solutionBox.replaceChildren(renderSolutionBox(solutionFiles, t));
  solutionOpen = true;
  nodes.solutionBox.classList.remove("hidden");
  nodes.solutionToggle.setAttribute("aria-expanded", "true");
  nodes.solutionToggle.textContent = t("class.solution_hide");
}

function startEvalPoll() {
  if (evalPolling || !nodes) return;
  evalPolling = true;
  scheduleEvalPoll(evalRun);
}

function scheduleEvalPoll(run) {
  evalPoll = setTimeout(async () => {
    evalPoll = null;
    if (run !== evalRun || !nodes) {
      evalPolling = false;
      return;
    }
    await refreshEvaluation();
    if (run === evalRun && evalPolling && evalRunning) scheduleEvalPoll(run);
    else evalPolling = false;
  }, EVAL_POLL_MS);
}

function stopEvalPoll() {
  evalRun += 1;
  if (evalPoll !== null) clearTimeout(evalPoll);
  evalPoll = null;
  evalPolling = false;
}
