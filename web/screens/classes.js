// The classes screen: one card per technology. Without a course, the starting form; then the companion's starting
// questions and the route of classes, where each class is prepared: its status, the package it asks for, the class
// itself (with the companion, in the session screen), VS Code and its terminal once it is ready, and its command log.
// The pure helpers are in route.js (the route's summary, moving a class, the links' labels, what a course in `start`
// does next) and prep.js (a class's preparation).
import { t } from "../i18n.js";
import { $, el, notInitialized, showStatus, fetchJson, postJson, sendJson } from "../ui.js";
import { button, iconButton } from "../components/button.js";
import { card } from "../components/card.js";
import { CHECK_ROW, CHECKBOX, FOCUS_RING } from "../components/classes.js";
import { field, textArea, textInput } from "../components/field.js";
import { tag } from "../components/tag.js";
import { buttonRow, CARD_HEAD, CARD_TITLE, COLUMN, DOC_LINK, FAILURE, INSET, NOTE, ROW, TAGS, TITLE } from "./frame.js";
import { canRebuild, docLabel, moveClass, routeSummary, startStep } from "./route.js";
import { canPrepare, canRemove, commandLine, POLL_MS, prepareLabel, preparingClass, statusLine } from "./prep.js";
import { createEvalProgress, evaluatingClass, formatScore, renderEvaluation, renderSolutionBox } from "../classes-review.js";
import {
  ACTIVITY_POLL_MS, COURSE_STAGE_KEYS, PREP_STAGE_KEYS, activityLines, courseProgressState, createLiveProgress,
  prepProgressState,
} from "../classes-progress.js";

const KNOWLEDGE_MAX = 20000;
const ANSWER_MAX = 2000;
const REQUEST_MAX = 500;

// Every class is written out whole (Tailwind finds them by scanning this file; the screens' frame is in frame.js).
// The route: an ordered list of insets on the page's tone (a card never goes inside another one); without classes it
// takes no room. Each class has its title and its kind on a row with its buttons, which wrap under the title when they
// do not fit.
const ROUTE = "m-0 flex min-w-0 list-none flex-col gap-2 p-0 empty:hidden";
const CLASS_ROW = "flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1";
const CLASS_TITLE = "m-0 min-w-0 flex-[1_1_12rem] text-sm font-semibold text-text wrap-anywhere";
const CLASS_ACTIONS = "ml-auto flex shrink-0 items-center gap-1";
// The input of a requested class takes what its button leaves on the row; under 14 rem the button wraps below it.
const REQUEST_INPUT = "flex-[1_1_14rem]";
// A card's title: a repaint may give it the focus (see restoreFocus), so it shows the focus ring too.
const HEAD_TITLE = `${CARD_TITLE} rounded-sm ${FOCUS_RING}`;
// A class's command log: a summary with a 44 px tall hit area and the focus ring, over its lines, one per command.
const LOG = "min-w-0";
const LOG_SUMMARY = `min-h-11 cursor-pointer rounded-[10px] py-3 text-sm font-semibold text-accent-strong ${FOCUS_RING}`;
const LOG_LINES = "flex min-w-0 flex-col gap-1 pb-1";
const LOG_LINE = "m-0 font-mono text-xs text-text wrap-anywhere";

// The tone of a class's kind tag (an unknown kind is neutral).
const KIND_TONES = { new: "accent", review: "neutral" };

// The tags of the controls that can carry a focus key (see restoreFocus).
const CONTROL_TAGS = "button, summary, a, input, select, textarea";

const state = {
  technologies: [],
  docker: null, // what is wrong with Docker (its reason, in Spanish), or null: then no class can be prepared
  loads: 0, // number of the latest load: a late answer never overwrites a newer one
  // Per technology: { forming, knowledge, knowsNothing, answers, requestText, busy, status, statusKind, created,
  // launched, focus, openLogs }. `created` and `launched`: the ids of the courses created and launched in this page;
  // `focus`: where the focus goes back after a repaint ({ key, group }, see restoreFocus); `openLogs`: the ids of the
  // classes whose command log is open.
  views: new Map(),
  cards: new Map(), // per technology: its card on the page
  statusNodes: new Map(), // per class: its status line on the page, which the poll changes in place
  courseProgressNodes: new Map(), // per technology: live progress widget for route/questions/single_class
  prepNodes: new Map(), // per class: live progress widget while preparing
  evalNodes: new Map(), // per class: its live evaluation progress bar on the page
  logNodes: new Map(), // per class with a command log: the box of its lines on the page
  poll: null, // the running poll, { timer }, or null (see startPoll)
};

// Builds the screen; the cards are drawn by loadClasses, each time the screen is shown.
export function mountClasses(panel) {
  const docker = el("p", `${FAILURE} hidden`);
  docker.id = "classes-docker";
  const status = el("p", "hint hidden");
  status.id = "classes-status";
  const list = el("div", "flex min-w-0 flex-col gap-3");
  list.id = "technology-list";
  const column = el("div", COLUMN);
  column.append(el("h2", TITLE, t("classes.title")), el("p", NOTE, t("classes.hint")), docker, status, list);
  panel.append(column);
}

// Set by initClasses: `startClass(id)` opens a ready class in the session screen (every other control is drawn with its
// card).
let startClass = notInitialized("initClasses");

export function initClasses(callbacks) {
  ({ startClass } = callbacks);
}

export async function loadClasses() {
  const load = ++state.loads;
  let data;
  try {
    data = await fetchJson("/api/technologies");
  } catch (err) {
    if (load !== state.loads) return;
    state.technologies = [];
    state.docker = null;
    showDocker();
    renderAll();
    showStatus($("classes-status"), t("classes.load_failed", { message: err.message }), "hint error");
    return;
  }
  if (load !== state.loads) return;
  showStatus($("classes-status"), "");
  state.technologies = data.technologies;
  state.docker = data.docker ?? null;
  showDocker();
  renderAll();
  startPoll();
}

// The Docker warning under the screen's note: shown with its reason while Docker does not answer.
function showDocker() {
  const node = $("classes-docker");
  node.textContent = state.docker ? t("classes.docker_problem", { reason: state.docker }) : "";
  node.classList.toggle("hidden", !state.docker);
}

function viewOf(techId) {
  if (!state.views.has(techId)) {
    state.views.set(techId, {
      forming: false, knowledge: "", knowsNothing: false, answers: [], requestText: "",
      busy: false, busyKind: "", status: "", statusKind: "error", created: new Set(), launched: new Set(),
      focus: null, openLogs: new Set(), openReviews: new Set(), openSolutions: new Set(),
      terminalOpen: true, prepTerminalOpen: true,
    });
  }
  return state.views.get(techId);
}

const techOf = (techId) => state.technologies.find((tech) => tech.id === techId);

function renderAll() {
  const list = $("technology-list");
  const old = new Map(state.cards);
  const hadFocus = new Map(state.technologies.map((tech) => [tech.id, noteFocus(tech.id, old.get(tech.id))]));
  state.cards.clear();
  state.statusNodes.clear();
  state.courseProgressNodes.clear();
  state.prepNodes.clear();
  state.evalNodes.clear();
  state.logNodes.clear();
  const nodes = state.technologies.map((tech) => {
    const node = buildCard(tech);
    state.cards.set(tech.id, node);
    return node;
  });
  list.replaceChildren(...nodes);
  for (const tech of state.technologies) restoreFocus(tech.id, hadFocus.get(tech.id));
  for (const tech of state.technologies) maybeLaunch(tech.id);
}

function renderCard(techId) {
  const tech = techOf(techId);
  const old = state.cards.get(techId);
  if (!tech || !old || !old.isConnected) return;
  const hadFocus = noteFocus(techId, old);
  const node = buildCard(tech);
  state.cards.set(techId, node);
  old.replaceWith(node);
  restoreFocus(techId, hadFocus);
  maybeLaunch(techId);
}

// Before a card is replaced, where its focus is: on one of its controls with a key, `view.focus` keeps that key and its
// group; elsewhere in the card (its title), `view.focus` stays as it was; outside the card, it is forgotten. True if
// the focus is in the card.
function noteFocus(techId, old) {
  const view = viewOf(techId);
  const active = document.activeElement;
  if (!old || !active || !old.contains(active)) {
    view.focus = null;
    return false;
  }
  if (active.dataset?.focus) view.focus = { key: active.dataset.focus, group: active.dataset.focusGroup ?? null };
  return true;
}

// After a card is replaced, a repaint never drops the focus to the page: if it was in the card, it goes to the control
// with its key; else to the first enabled control of its group (the same class: the control is gone, or disabled now);
// else to the card's title, keeping `view.focus` so that the next repaint, when the request ends, tries again. While
// the card waits for a request its title holds the focus: the class's buttons are disabled then, and a control that
// never is (its command log) would otherwise take the focus and keep it after the request.
function restoreFocus(techId, hadFocus) {
  const node = state.cards.get(techId);
  const view = viewOf(techId);
  if (!node || !hadFocus) return;
  if (view.focus) {
    const keyed = [...node.querySelectorAll(CONTROL_TAGS)].filter((control) => control.dataset.focus);
    const usable = (control) => Boolean(control) && !control.disabled;
    const own = keyed.find((control) => control.dataset.focus === view.focus.key);
    const group = view.focus.group;
    const target = usable(own) ? own
      : !view.busy && group && keyed.find((control) => control.dataset.focusGroup === group && usable(control));
    if (target) {
      target.focus();
      return;
    }
  }
  node.querySelector("h3")?.focus();
}

// Gives a control its stable focus key and, for a class's controls, its group (see restoreFocus).
function withFocusKey(control, key, group) {
  control.dataset.focus = key;
  if (group) control.dataset.focusGroup = group;
  return control;
}

// Keeps the course the API returned and repaints the card (it invalidates the loads in flight: they would bring the
// course as it was).
function applyCourse(techId, course) {
  const tech = techOf(techId);
  if (!tech) return;
  tech.course = course;
  state.loads += 1;
  renderCard(techId);
  startPoll(); // the load it invalidated may have been the one that would start the poll
}

// Puts a class as the API returned it (/api/classes/{id}) in its course and refreshes passed count.
function storeClass(detail) {
  const cls = { ...detail };
  delete cls.course_id;
  delete cls.commands;
  delete cls.evaluations;
  for (const tech of state.technologies) {
    const classes = tech.course?.classes ?? [];
    const index = classes.findIndex((other) => other.id === cls.id);
    if (index >= 0) {
      classes[index] = cls;
      tech.course.passed = classes.filter((other) => other.status === "passed").length;
      return;
    }
  }
}

// After preparing a class or deciding on its package: keeps the class the API returned and repaints every card, since
// whether a class can be prepared depends on the whole app (one preparation at a time); then the poll starts (it
// invalidates the loads in flight, as applyCourse does).
function applyClass(detail) {
  storeClass(detail);
  state.loads += 1;
  renderAll();
  startPoll();
}

function applyCourseProgress(techId, kind, activity) {
  const widget = state.courseProgressNodes.get(techId);
  if (!widget) return;
  const info = courseProgressState(kind, activity);
  widget.update({
    stepText: t(info.stepKey),
    percent: info.percent,
    stageIndex: info.stageIndex,
    hintText: t(info.hintKey, info.hintParams),
    elapsedSeconds: activity?.elapsed_s ?? 0,
    lines: activity?.lines ?? [],
  });
}

function applyPrepProgress(cls, detail = null) {
  const widget = state.prepNodes.get(cls.id);
  if (!widget) return;
  const activity = detail?.activity ?? cls.activity ?? null;
  const stepText = detail?.prep_step ?? cls.prep_step ?? "";
  const commands = detail?.commands ?? cls.commands ?? [];
  const info = prepProgressState(stepText, activity);
  widget.update({
    stepText: t("classes.status_preparing", { step: stepText }),
    percent: info.percent,
    stageIndex: info.stageIndex,
    hintText: t(info.hintKey, info.hintParams),
    elapsedSeconds: activity?.elapsed_s ?? 0,
    lines: activityLines(activity, commands, t),
  });
}

// One request at a time per card. Returns its result, or null if it failed or if the course changed meanwhile (a late
// answer is dropped). The reason of a failure shows in the card's status line.
async function run(techId, busyText, request, { kind = "" } = {}) {
  const view = viewOf(techId);
  if (view.busy) return null;
  const courseId = techOf(techId)?.course?.id ?? null;
  view.busy = true;
  view.busyKind = kind;
  view.status = busyText;
  view.statusKind = "hint";
  renderCard(techId);
  let stopped = false;
  let timer = null;
  const pollActivity = async (first = false) => {
    if (stopped || !view.busy || !courseId) return;
    if (!first && classesShown()) {
      try {
        const snap = await fetchJson(`/api/courses/${courseId}/activity`);
        if (!stopped && view.busy) applyCourseProgress(techId, kind, snap);
      } catch {
        // Silent retry on next poll turn
      }
    }
    if (!stopped && view.busy) {
      timer = setTimeout(() => pollActivity(false), first ? 250 : ACTIVITY_POLL_MS);
    }
  };
  if (kind && courseId) pollActivity(true);
  let result = null;
  let failure = "";
  try {
    result = await request();
  } catch (err) {
    failure = err.message;
  } finally {
    stopped = true;
    if (timer) clearTimeout(timer);
    view.busy = false;
    view.busyKind = "";
  }
  const stale = (techOf(techId)?.course?.id ?? null) !== courseId;
  view.status = stale ? "" : failure;
  view.statusKind = "error";
  if (stale || failure) {
    renderCard(techId);
    return null;
  }
  return result;
}

// --- The poll: while a class of the app is being prepared and this screen is shown ---

const classesShown = () => !$("tab-classes").classList.contains("hidden");
const activePollClass = () => preparingClass(state.technologies) ?? evaluatingClass(state.technologies);

// Starts the poll if a class is being prepared or evaluated and the screen is shown: a single chain of setTimeout.
function startPoll() {
  if (state.poll || !classesShown() || !activePollClass()) return;
  const poll = { timer: null };
  state.poll = poll;
  nextTurn(poll);
}

function nextTurn(poll) {
  poll.timer = setTimeout(() => pollTurn(poll), POLL_MS);
}

function stopPoll() {
  if (state.poll) clearTimeout(state.poll.timer);
  state.poll = null;
}

async function pollTurn(poll) {
  if (state.poll !== poll) return;
  const cls = activePollClass();
  if (!cls || !classesShown()) {
    stopPoll();
    return;
  }
  const wasPreparing = cls.status === "preparing";
  let detail = null;
  try {
    detail = await fetchJson(`/api/classes/${cls.id}`);
  } catch {
    // A failed poll stays silent and does not stop: the next turn asks again.
  }
  if (state.poll !== poll) return; // stopped while its request was out
  const finished = detail && (wasPreparing ? detail.status !== "preparing" : detail.eval_status !== "running");
  if (finished) {
    stopPoll();
    storeClass(detail);
    renderAll();
    loadClasses();
    return;
  }
  if (detail) {
    storeClass(detail);
    showProgress(detail);
  }
  nextTurn(poll);
}

// The class being prepared, in place: its live progress widget/status line and, if its log is open, the log's lines.
function showProgress(detail) {
  const status = state.statusNodes.get(detail.id);
  if (status) status.textContent = statusLine(detail, t);
  if (detail.status === "preparing") applyPrepProgress(detail, detail);
  state.evalNodes.get(detail.id)?.update({
    running: detail.eval_status === "running",
    step: detail.eval_step,
    stage: detail.eval_stage,
    commands: detail.commands,
  });
  const lines = state.logNodes.get(detail.id);
  const open = state.technologies.some((tech) => state.views.get(tech.id)?.openLogs.has(detail.id));
  if (lines && open) fillLog(lines, detail.commands);
}

// What comes next for a course in `start` (see startStep).
function stepOf(view, course) {
  return startStep({ busy: view.busy, created: view.created.has(course.id), launched: view.launched.has(course.id) });
}

// The next step of a course in `start` (the questions or, if he knows nothing, the route) spends the subscription: it
// launches by itself, and once, only if the course was just created in this page. Otherwise it waits for "Continue"
// or "Retry".
function maybeLaunch(techId) {
  const course = techOf(techId)?.course;
  if (course && course.status === "start" && stepOf(viewOf(techId), course) === "launch") launchStart(techId);
}

async function launchStart(techId) {
  const course = techOf(techId)?.course;
  if (!course) return;
  const view = viewOf(techId);
  if (view.busy) return;
  view.launched.add(course.id);
  const next = course.knows_nothing
    ? await run(techId, t("classes.route_busy"), () => postJson(`/api/courses/${course.id}/route`, { answers: [] }),
      { kind: "route" })
    : await run(techId, t("classes.questions_busy"), () => postJson(`/api/courses/${course.id}/questions`, {}),
      { kind: "questions" });
  if (next) applyCourse(techId, next);
}

// "Continue" and "Retry": before asking Claude for the step, it checks what the server has (it may be doing it or have
// done it already, e.g. after a reload of the page); the step is only asked for if the course is still in `start`.
async function reloadThenStart(techId) {
  const view = viewOf(techId);
  const before = techOf(techId)?.course;
  if (!before || view.busy) return;
  view.busy = true;
  view.status = "";
  renderCard(techId);
  let data = null;
  try {
    data = await fetchJson("/api/technologies");
  } catch (err) {
    view.status = err.message;
  }
  view.busy = false;
  if (!data) {
    renderCard(techId);
    return;
  }
  state.loads += 1;
  state.technologies = data.technologies;
  state.docker = data.docker ?? null;
  showDocker();
  const now = techOf(techId)?.course;
  if (now && now.id === before.id && now.status === "start") {
    renderCard(techId);
    launchStart(techId);
    return;
  }
  renderAll();
  startPoll();
}

function buildCard(tech) {
  const view = viewOf(tech.id);
  const node = card();
  const course = tech.course;
  const status = el("p", "hint hidden");
  const showCourseProgress = Boolean(course && view.busy && view.busyKind);
  showStatus(status, showCourseProgress ? "" : view.status, view.statusKind === "hint" ? "hint" : "error");
  if (!course) node.append(...startBlock(tech, view));
  else if (course.status === "start") node.append(...waitingBlock(tech, view));
  else if (course.status === "questions") node.append(...questionsBlock(tech, course, view));
  else node.append(...routeBlock(tech, course, view));
  if (showCourseProgress) {
    const widget = createLiveProgress({
      translate: t,
      ariaLabel: t("classes.course_progress_label"),
      stageKeys: COURSE_STAGE_KEYS[view.busyKind] ?? COURSE_STAGE_KEYS.route,
      initialOpen: view.terminalOpen,
      onToggle: (open) => { view.terminalOpen = open; },
    });
    state.courseProgressNodes.set(tech.id, widget);
    applyCourseProgress(tech.id, view.busyKind, null);
    node.append(widget.node);
  }
  node.append(status);
  return node;
}

// The heading row of a card: the technology (or its route), then whatever goes beside it ("Start", the route's
// summary), aligned to the top when the title takes two lines.
function cardHead(title, ...beside) {
  const head = el("div", `${CARD_HEAD} items-start`);
  const heading = el("h3", HEAD_TITLE, title);
  heading.tabIndex = -1; // a repaint may give it the focus (restoreFocus), but it is never a Tab stop
  head.append(heading, ...beside);
  return head;
}

function startBlock(tech, view) {
  if (!view.forming) {
    const start = button({ label: t("classes.start"), onClick: () => {
      view.forming = true;
      renderCard(tech.id);
    } });
    return [cardHead(tech.name, withFocusKey(start, "start"))];
  }
  // This id only ties the label to its control (label.htmlFor): nothing looks it up.
  const knowledge = textArea({ id: `classes-knowledge-${tech.id}`, rows: 5 });
  knowledge.maxLength = KNOWLEDGE_MAX;
  knowledge.value = view.knowledge;
  knowledge.disabled = view.knowsNothing;
  knowledge.addEventListener("input", () => { view.knowledge = knowledge.value; });
  withFocusKey(knowledge, "knowledge");
  const nothing = el("input", CHECKBOX);
  nothing.type = "checkbox";
  nothing.checked = view.knowsNothing;
  nothing.addEventListener("change", () => {
    view.knowsNothing = nothing.checked;
    knowledge.disabled = nothing.checked;
  });
  withFocusKey(nothing, "nothing");
  const nothingLabel = el("label", CHECK_ROW);
  nothingLabel.append(nothing, document.createTextNode(t("classes.knows_nothing")));
  const problem = el("p", "error hidden");
  const go = button({ label: t("classes.continue"), variant: "primary", onClick: async () => {
    const text = view.knowsNothing ? "" : view.knowledge.trim();
    if (!text && !view.knowsNothing) {
      showStatus(problem, t("classes.knowledge_required"));
      return;
    }
    const course = await run(tech.id, "", () => postJson("/api/courses", {
      technology: tech.id, knowledge: text, knows_nothing: view.knowsNothing,
    }));
    if (course) {
      view.forming = false;
      view.created.add(course.id); // he just pressed "Continue": its next step launches by itself
      applyCourse(tech.id, course);
    }
  } });
  go.disabled = view.busy;
  const cancel = button({ label: t("classes.cancel"), variant: "ghost", onClick: () => {
    view.forming = false;
    renderCard(tech.id);
  } });
  cancel.disabled = view.busy;
  return [
    cardHead(tech.name),
    field({ label: t("classes.knowledge_label", { name: tech.name }), control: knowledge,
      hint: t("classes.knowledge_hint") }),
    nothingLabel,
    buttonRow(withFocusKey(go, "continue"), withFocusKey(cancel, "cancel")),
    problem,
  ];
}

// A course in `start`: just created here, its next step launches by itself; if it failed, the reason (in the status
// line) and "Retry". If it was already in `start` when the screen loaded, nothing launches: "Continue".
function waitingBlock(tech, view) {
  const actions = buttonRow();
  const step = stepOf(view, tech.course);
  if (step === "retry" || step === "continue") {
    const label = step === "retry" ? t("classes.retry") : t("classes.continue");
    actions.append(withFocusKey(button({ label, variant: "primary", onClick: () => reloadThenStart(tech.id) }), step));
  }
  actions.append(dropButton(tech, tech.course, view));
  return [cardHead(tech.name), actions];
}

function questionsBlock(tech, course, view) {
  const fields = course.questions.map((q, index) => {
    // This id only ties the label (the question) to its control: nothing looks it up.
    const input = textArea({ id: `classes-answer-${course.id}-${index}`, rows: 3 });
    input.maxLength = ANSWER_MAX;
    input.value = view.answers[index] ?? q.answer ?? "";
    input.disabled = view.busy;
    input.addEventListener("input", () => { view.answers[index] = input.value; });
    return field({ label: q.question, control: withFocusKey(input, `answer-${index}`) });
  });
  const send = button({ label: t("classes.propose_route"), variant: "primary", onClick: async () => {
    const answers = course.questions.map((q, index) => (view.answers[index] ?? q.answer ?? "").trim());
    const next = await run(tech.id, t("classes.route_busy"),
      () => postJson(`/api/courses/${course.id}/route`, { answers }), { kind: "route" });
    if (next) {
      view.answers = [];
      applyCourse(tech.id, next);
    }
  } });
  send.disabled = view.busy;
  return [
    cardHead(tech.name),
    el("p", NOTE, t("classes.answers_hint")),
    ...fields,
    buttonRow(withFocusKey(send, "propose"), dropButton(tech, course, view)),
  ];
}

// Only https addresses become links; anything else shows on a tag.
const isHttps = (url) => String(url).startsWith("https://");

// A link that opens an official page (or a package's page) in a new tab, without giving it the page nor the referrer.
// Its focus key has no group: a link is never disabled, so it never stands in for a disabled control (restoreFocus).
function pageLink(url, text, key) {
  const link = el("a", DOC_LINK, text);
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return withFocusKey(link, key);
}

// The links to a class's official pages (an address that is not https shows as it is, on a tag).
function docsLine(cls) {
  const row = el("div", TAGS);
  cls.doc_urls.forEach((url, index) => {
    row.append(isHttps(url) ? pageLink(url, docLabel(url), `doc-${cls.id}-${index}`) : tag(url));
  });
  return row;
}

// What a class shows for its status: "Prepare" (pending, or "Prepare again" after a failure); the package it asks for,
// with the decision; or, once ready (or passed), the class itself, then VS Code and its terminal with how to use them.
function prepBlock(tech, cls, view, group) {
  if (cls.status === "pending" || cls.status === "failed_prep") {
    const prepare = button({ label: prepareLabel(cls, t), size: "sm", onClick: () => prepareClass(tech.id, cls.id) });
    prepare.setAttribute("aria-label", cls.status === "failed_prep"
      ? t("classes.prepare_again_label", { title: cls.title }) : t("classes.prepare_label", { title: cls.title }));
    prepare.disabled = view.busy
      || !canPrepare(cls, { anyPreparing: Boolean(preparingClass(state.technologies)), dockerProblem: state.docker });
    return [buttonRow(withFocusKey(prepare, `prepare-${cls.id}`, group))];
  }
  if (cls.status === "needs_approval" && cls.pending_package) {
    const pkg = cls.pending_package;
    const link = el("div", TAGS);
    link.append(isHttps(pkg.url) ? pageLink(pkg.url, pkg.name, `package-${cls.id}`) : tag(pkg.name));
    const approve = button({ label: t("classes.approve", { name: pkg.name }), variant: "primary", size: "sm",
      onClick: () => decidePackage(tech.id, cls.id, true) });
    const deny = button({ label: t("classes.deny", { name: pkg.name }), size: "sm",
      onClick: () => decidePackage(tech.id, cls.id, false) });
    approve.disabled = view.busy;
    deny.disabled = view.busy;
    const nodes = [link, el("p", NOTE, t("classes.package_why", { why: pkg.why }))];
    if (pkg.docs) nodes.push(el("p", NOTE, t("classes.package_docs", { domain: pkg.docs })));
    nodes.push(buttonRow(withFocusKey(approve, `approve-${cls.id}`, group), withFocusKey(deny, `deny-${cls.id}`, group)));
    return nodes;
  }
  if (cls.status === "ready" || cls.status === "passed") {
    const open = button({ label: t("classes.open_class"), variant: "primary", size: "sm",
      onClick: () => startClass(cls.id) });
    open.setAttribute("aria-label", t("classes.open_class_label", { title: cls.title }));
    open.disabled = view.busy;
    const vscode = button({ label: t("classes.open_vscode"), size: "sm",
      onClick: () => openClass(tech.id, cls.id, "vscode") });
    vscode.setAttribute("aria-label", t("classes.open_vscode_label", { title: cls.title }));
    const terminal = button({ label: t("classes.open_terminal"), size: "sm",
      onClick: () => openClass(tech.id, cls.id, "terminal") });
    terminal.setAttribute("aria-label", t("classes.open_terminal_label", { title: cls.title }));
    vscode.disabled = view.busy;
    terminal.disabled = view.busy;
    const stopEnv = button({ label: t("classes.stop_environment"), size: "sm", variant: "ghost",
      onClick: () => stopEnvironment(tech.id, cls.id) });
    stopEnv.setAttribute("aria-label", t("classes.stop_environment_label", { title: cls.title }));
    stopEnv.disabled = view.busy;
    return [
      buttonRow(withFocusKey(open, `open-${cls.id}`, group), withFocusKey(vscode, `vscode-${cls.id}`, group),
        withFocusKey(terminal, `terminal-${cls.id}`, group), withFocusKey(stopEnv, `stop-env-${cls.id}`, group)),
      el("p", NOTE, t("classes.ready_help")),
    ];
  }
  return [];
}

function lazyDetails({ cls, openSet, heading, ariaLabel, focusKey, group, loader }) {
  const details = el("details", LOG);
  const summary = el("summary", LOG_SUMMARY, heading);
  summary.setAttribute("aria-label", ariaLabel);
  const box = el("div", LOG_LINES);
  details.append(withFocusKey(summary, focusKey, group), box);
  let asked = false;
  const ask = () => {
    asked = true;
    loader(box);
  };
  details.addEventListener("toggle", () => {
    if (details.open) {
      openSet.add(cls.id);
      if (!asked) ask();
    } else {
      openSet.delete(cls.id);
      asked = false;
    }
  });
  if (openSet.has(cls.id)) {
    details.open = true;
    ask();
  }
  return { details, box };
}

// A class's command log, closed at first. Opening it asks for the class and shows a line per command.
function commandLog(cls, view, group) {
  const { details, box } = lazyDetails({
    cls,
    openSet: view.openLogs,
    heading: t("classes.commands"),
    ariaLabel: t("classes.commands_label", { title: cls.title }),
    focusKey: `log-${cls.id}`,
    group,
    loader: (target) => loadLog(cls.id, target),
  });
  state.logNodes.set(cls.id, box);
  return details;
}

function reviewDetails(cls, view, group) {
  return lazyDetails({
    cls,
    openSet: view.openReviews,
    heading: t("classes.review_details"),
    ariaLabel: t("classes.review_details_label", { title: cls.title }),
    focusKey: `review-${cls.id}`,
    group,
    loader: (target) => loadReview(cls.id, target),
  }).details;
}

function solutionDetails(cls, view, group) {
  return lazyDetails({
    cls,
    openSet: view.openSolutions,
    heading: t("classes.solution_details"),
    ariaLabel: t("classes.solution_details_label", { title: cls.title }),
    focusKey: `solution-${cls.id}`,
    group,
    loader: (target) => loadSolution(cls.id, target),
  }).details;
}

async function loadReview(classId, target) {
  let detail;
  try {
    detail = await fetchJson(`/api/classes/${classId}`);
  } catch (err) {
    target.replaceChildren(el("p", FAILURE, t("classes.review_failed", { message: err.message })));
    return;
  }
  const latest = (detail.evaluations ?? [])[0];
  if (!latest?.review) {
    target.replaceChildren(el("p", NOTE, t("classes.review_empty")));
    return;
  }
  target.replaceChildren(renderEvaluation(latest, t));
}

async function loadSolution(classId, target) {
  let data;
  try {
    data = await fetchJson(`/api/classes/${classId}/solution`);
  } catch (err) {
    target.replaceChildren(el("p", FAILURE, t("classes.solution_failed", { message: err.message })));
    return;
  }
  target.replaceChildren(renderSolutionBox(data.files, t));
}

async function loadLog(classId, lines) {
  let detail;
  try {
    detail = await fetchJson(`/api/classes/${classId}`);
  } catch (err) {
    lines.replaceChildren(el("p", FAILURE, t("classes.commands_failed", { message: err.message })));
    return;
  }
  fillLog(lines, detail.commands);
}

function fillLog(lines, commands) {
  if (!commands.length) {
    lines.replaceChildren(el("p", NOTE, t("classes.commands_empty")));
    return;
  }
  lines.replaceChildren(...commands.map((entry) => el("p", LOG_LINE, commandLine(entry, t))));
}

// "Prepare" and "Prepare again": the class comes back in `preparing`.
async function prepareClass(techId, classId) {
  const detail = await run(techId, "", () => sendJson(`/api/classes/${classId}/prepare`, "POST"));
  if (detail) applyClass(detail);
}

// Approves (and installs) or refuses the package a class asks for; either way its preparation starts again.
async function decidePackage(techId, classId, approve) {
  const detail = await run(techId, "", () => postJson(`/api/classes/${classId}/package`, { approve }));
  if (detail) applyClass(detail);
}

// Opens a ready class in VS Code or its terminal ("vscode" or "terminal"). Nothing changes: the card only leaves its
// busy state; a failure shows in its status line.
async function openClass(techId, classId, what) {
  const done = await run(techId, "", async () => {
    await sendJson(`/api/classes/${classId}/${what}`, "POST");
    return true;
  });
  if (done) renderCard(techId);
}

// Stops a ready class's environment (its containers); the card says so in its status line.
async function stopEnvironment(techId, classId) {
  const done = await run(techId, "", async () => {
    await sendJson(`/api/classes/${classId}/environment/stop`, "POST");
    return true;
  });
  if (!done) return;
  const view = viewOf(techId);
  view.status = t("classes.environment_stopped");
  view.statusKind = "hint";
  renderCard(techId);
}

function routeBlock(tech, course, view) {
  const ids = course.classes.map((c) => c.id);
  const move = async (id, delta) => {
    const next = await run(tech.id, "",
      () => sendJson(`/api/courses/${course.id}/order`, "PUT", { class_ids: moveClass(ids, id, delta) }));
    if (next) applyCourse(tech.id, next);
  };
  const route = el("ol", ROUTE);
  course.classes.forEach((c, index) => {
    const group = `class-${c.id}`; // the class's controls, for the focus (see restoreFocus)
    const up = iconButton({ icon: "chevron-up", label: t("classes.move_up", { title: c.title }), variant: "ghost",
      onClick: () => move(c.id, -1) });
    const down = iconButton({ icon: "chevron-down", label: t("classes.move_down", { title: c.title }),
      variant: "ghost", onClick: () => move(c.id, 1) });
    up.disabled = view.busy || index === 0;
    down.disabled = view.busy || index === course.classes.length - 1;
    const actions = el("div", CLASS_ACTIONS);
    actions.append(withFocusKey(up, `up-${c.id}`, group), withFocusKey(down, `down-${c.id}`, group));
    if (canRemove(c)) {
      const remove = button({ label: t("classes.remove_class"), variant: "danger", size: "sm", onClick: async () => {
        if (!confirm(t("classes.confirm_remove_class", { title: c.title }))) return;
        const done = await run(tech.id, "", async () => {
          await sendJson(`/api/courses/${course.id}/classes/${c.id}`, "DELETE");
          return true;
        });
        if (!done) return;
        const classes = course.classes.filter((other) => other.id !== c.id);
        applyCourse(tech.id, { ...course, classes, total: classes.length });
      } });
      remove.setAttribute("aria-label", t("classes.remove_class_label", { title: c.title }));
      remove.disabled = view.busy;
      actions.append(withFocusKey(remove, `remove-${c.id}`, group));
    }
    const tone = Object.hasOwn(KIND_TONES, c.kind) ? KIND_TONES[c.kind] : "neutral";
    const row = el("div", CLASS_ROW);
    const titleText = c.status === "passed" ? `✓ ${index + 1}. ${c.title}` : `${index + 1}. ${c.title}`;
    row.append(el("p", CLASS_TITLE, titleText), tag(c.kind_label, tone));
    if (c.score !== null && c.score !== undefined) {
      row.append(tag(formatScore(c.score, t), c.status === "passed" ? "accent" : "neutral"));
    }
    row.append(actions);
    const item = el("li", INSET);
    item.append(row);
    const line = statusLine(c, t);
    if (c.status === "preparing") {
      const prepWidget = createLiveProgress({
        translate: t,
        ariaLabel: t("classes.prep_progress_label"),
        stageKeys: PREP_STAGE_KEYS,
        initialOpen: view.prepTerminalOpen,
        onToggle: (open) => { view.prepTerminalOpen = open; },
      });
      state.prepNodes.set(c.id, prepWidget);
      applyPrepProgress(c);
      item.append(prepWidget.node);
    } else if (line) {
      const failedLine = c.status === "failed_prep" || c.eval_status === "failed";
      const status = el("p", failedLine ? FAILURE : NOTE, line);
      state.statusNodes.set(c.id, status);
      item.append(status);
    }
    if (c.eval_status === "running") {
      const progress = createEvalProgress(t);
      progress.update({ running: true, step: c.eval_step, stage: c.eval_stage, commands: [] });
      state.evalNodes.set(c.id, progress);
      item.append(progress.node);
    }
    if (c.why) item.append(el("p", NOTE, c.why));
    if (c.doc_urls.length) item.append(docsLine(c));
    item.append(...prepBlock(tech, c, view, group));
    if (c.score !== null && c.score !== undefined) item.append(reviewDetails(c, view, group));
    if (c.status === "passed") item.append(solutionDetails(c, view, group));
    if (c.status !== "pending") item.append(commandLog(c, view, group));
    route.append(item);
  });

  const request = textInput({ maxLength: REQUEST_MAX, placeholder: t("classes.request_placeholder") });
  request.setAttribute("aria-label", t("classes.request_placeholder"));
  request.classList.add(REQUEST_INPUT);
  request.value = view.requestText;
  request.disabled = view.busy;
  request.addEventListener("input", () => { view.requestText = request.value; });
  const ask = button({ label: t("classes.request"), onClick: async () => {
    const text = view.requestText.trim();
    if (!text) return;
    const result = await run(tech.id, t("classes.class_busy"),
      () => postJson(`/api/courses/${course.id}/classes`, { request: text }), { kind: "single_class" });
    if (!result) return;
    if (result.missing) {
      view.status = result.missing; // the input keeps what he wrote
      view.statusKind = "hint";
      applyCourse(tech.id, result.course);
      return;
    }
    view.requestText = "";
    applyCourse(tech.id, result.course);
  } });
  ask.disabled = view.busy;
  const askRow = el("div", ROW);
  askRow.append(withFocusKey(request, "request"), withFocusKey(ask, "ask"));

  const actions = buttonRow();
  if (canRebuild(course)) {
    const rebuild = button({ label: t("classes.rebuild"), variant: "ghost", onClick: async () => {
      if (!confirm(t("classes.confirm_rebuild"))) return;
      const answers = course.questions.map((q) => q.answer);
      const next = await run(tech.id, t("classes.route_busy"),
        () => postJson(`/api/courses/${course.id}/route`, { answers }), { kind: "route" });
      if (next) applyCourse(tech.id, next);
    } });
    rebuild.disabled = view.busy;
    actions.append(withFocusKey(rebuild, "rebuild"));
  }
  actions.append(dropButton(tech, course, view));

  const head = cardHead(t("classes.route_title", { name: tech.name }), tag(routeSummary(course, t), "accent"));
  return [head, route, askRow, actions];
}

// "Delete the course", with a confirmation; it is there in every state that has a course.
function dropButton(tech, course, view) {
  const drop = button({ label: t("classes.drop"), variant: "danger", onClick: async () => {
    if (!confirm(t("classes.confirm_drop", { name: tech.name }))) return;
    const done = await run(tech.id, "", async () => {
      await sendJson(`/api/courses/${course.id}`, "DELETE");
      return true;
    });
    if (!done) return;
    state.views.delete(tech.id);
    applyCourse(tech.id, null);
  } });
  drop.disabled = view.busy;
  return withFocusKey(drop, "drop");
}
