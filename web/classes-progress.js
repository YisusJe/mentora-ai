// Live progress bars and collapsible terminal logs for course generation and class preparation on web/screens/classes.js.
import { el } from "./ui.js";
import { FOCUS_RING } from "./components/classes.js";
import { NOTE } from "./screens/frame.js";
import { commandLine } from "./screens/prep.js";

export const ACTIVITY_POLL_MS = 1500;

const WRAP = "flex min-w-0 flex-col gap-2 rounded-[10px] border border-line bg-bg px-3 py-2.5";
const TOP_ROW = "flex min-w-0 flex-wrap items-center justify-between gap-2";
const STEP_LABEL = "m-0 min-w-0 flex-1 text-sm font-medium text-text wrap-anywhere";
const META_ROW = "flex shrink-0 items-center gap-2 font-mono text-xs text-muted";
const TRACK = "live-progress-bar h-2 overflow-hidden rounded-full bg-line";
const FILL = "h-full rounded-full bg-accent transition-[width] duration-300 animate-pulse";
const STAGE_LIST = "m-0 flex list-none flex-wrap gap-x-3 gap-y-1 p-0 text-xs";
const STAGE_DONE = "text-text";
const STAGE_ACTIVE = "font-semibold text-accent";
const STAGE_TODO = "text-muted";
const TERM_WRAP = "flex min-w-0 flex-col gap-1.5 pt-1";
const TERM_HEAD = "flex min-w-0 items-center justify-between gap-2";
const TERM_TITLE = "m-0 flex items-center gap-2 text-xs font-semibold text-muted";
const TERM_TOGGLE = `cursor-pointer rounded-md border border-line bg-card px-2 py-1 text-xs font-medium text-accent-strong ${FOCUS_RING}`;
const TERM_BOX = "max-h-56 overflow-y-auto rounded-[10px] border border-line bg-card p-2.5 font-mono text-xs leading-relaxed text-text";
const TERM_LINE = "m-0 whitespace-pre-wrap wrap-anywhere";
const TERM_EMPTY = "m-0 italic text-muted";

export const COURSE_STAGE_KEYS = {
  route: [
    "classes.course_stage_init",
    "classes.course_stage_docs",
    "classes.course_stage_write",
    "classes.course_stage_save",
  ],
  single_class: [
    "classes.course_stage_init",
    "classes.course_stage_docs",
    "classes.course_stage_write",
    "classes.course_stage_save",
  ],
  questions: [
    "classes.course_stage_init",
    "classes.course_stage_write",
    "classes.course_stage_save",
  ],
};

export const PREP_STAGE_KEYS = [
  "classes.prep_stage_env",
  "classes.prep_stage_write",
  "classes.prep_stage_check",
  "classes.prep_stage_fix",
  "classes.prep_stage_deliver",
];

const COURSE_STEP_KEYS = {
  route: "classes.course_step_route",
  questions: "classes.course_step_questions",
  single_class: "classes.course_step_single_class",
};

export function formatElapsed(seconds) {
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}m ${String(secs).padStart(2, "0")}s`;
}

export function courseProgressState(kind, activity) {
  const stage = String(activity?.stage ?? "init").toLowerCase();
  const docsRead = Math.max(0, Number(activity?.docs_read) || 0);
  const stepKey = Object.hasOwn(COURSE_STEP_KEYS, kind) ? COURSE_STEP_KEYS[kind] : COURSE_STEP_KEYS.route;
  if (kind === "questions") {
    if (stage === "saving") return { stepKey, stageIndex: 2, percent: 92, hintKey: "classes.course_hint_saving", hintParams: {} };
    if (stage === "retrying") return { stepKey, stageIndex: 1, percent: 75, hintKey: "classes.course_hint_retrying", hintParams: {} };
    if (stage === "writing" || stage === "docs") return { stepKey, stageIndex: 1, percent: 55, hintKey: "classes.course_hint_writing", hintParams: {} };
    return { stepKey, stageIndex: 0, percent: 15, hintKey: "classes.course_hint_init", hintParams: {} };
  }
  if (stage === "saving") return { stepKey, stageIndex: 3, percent: 95, hintKey: "classes.course_hint_saving", hintParams: {} };
  if (stage === "retrying") return { stepKey, stageIndex: 2, percent: 82, hintKey: "classes.course_hint_retrying", hintParams: {} };
  if (stage === "writing") return { stepKey, stageIndex: 2, percent: 70, hintKey: "classes.course_hint_writing", hintParams: {} };
  if (stage === "docs") {
    return {
      stepKey,
      stageIndex: 1,
      percent: Math.min(60, 30 + (docsRead * 4)),
      hintKey: docsRead > 0 ? "classes.course_hint_docs_count" : "classes.course_hint_docs",
      hintParams: { count: docsRead },
    };
  }
  return { stepKey, stageIndex: 0, percent: 15, hintKey: "classes.course_hint_init", hintParams: {} };
}

const PREP_STAGE_STATES = {
  setup: { stageIndex: 0, percent: 15, hintKey: "classes.prep_hint_env", hintParams: {} },
  checking: { stageIndex: 2, percent: 68, hintKey: "classes.prep_hint_check", hintParams: {} },
  fixing: { stageIndex: 3, percent: 82, hintKey: "classes.prep_hint_fix", hintParams: {} },
  delivering: { stageIndex: 4, percent: 95, hintKey: "classes.prep_hint_deliver", hintParams: {} },
};

function prepWritingState(docsRead) {
  return {
    stageIndex: 1,
    percent: Math.min(55, 35 + (docsRead * 2)),
    hintKey: docsRead > 0 ? "classes.prep_hint_write_docs" : "classes.prep_hint_write",
    hintParams: { count: docsRead },
  };
}

export function prepProgressState(stepText, activity) {
  const stage = String(activity?.stage ?? "").trim().toLowerCase();
  const docsRead = Math.max(0, Number(activity?.docs_read) || 0);
  if (stage === "writing") return prepWritingState(docsRead);
  if (Object.hasOwn(PREP_STAGE_STATES, stage)) {
    const preset = PREP_STAGE_STATES[stage];
    return { ...preset, hintParams: { ...preset.hintParams } };
  }
  const raw = String(stepText || activity?.stage || "").trim();
  if (/entreg|deliver|tipos/i.test(raw)) return { ...PREP_STAGE_STATES.delivering, hintParams: {} };
  if (/arregl|fix/i.test(raw)) return { ...PREP_STAGE_STATES.fixing, hintParams: {} };
  if (/comprueba|instalaci|check|tests/i.test(raw)) return { ...PREP_STAGE_STATES.checking, hintParams: {} };
  if (/escribe|documentaci|write|read/i.test(raw)) return prepWritingState(docsRead);
  return { ...PREP_STAGE_STATES.setup, hintParams: {} };
}

export function activityLines(activity, fallbackCommands, translate) {
  if (Array.isArray(activity?.lines) && activity.lines.length > 0) return activity.lines;
  if (Array.isArray(fallbackCommands) && fallbackCommands.length > 0) {
    return fallbackCommands.map((entry) => commandLine(entry, translate));
  }
  return [];
}

export function createLiveProgress({ translate, ariaLabel, stageKeys, initialOpen = true, onToggle }) {
  const wrap = el("div", WRAP);

  const topRow = el("div", TOP_ROW);
  const stepLabel = el("p", STEP_LABEL);
  stepLabel.setAttribute("aria-live", "polite");
  const meta = el("div", META_ROW);
  const elapsedLabel = el("span", "");
  const pctLabel = el("span", "");
  meta.append(elapsedLabel, pctLabel);
  topRow.append(stepLabel, meta);

  const track = el("div", TRACK);
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-label", ariaLabel);
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  track.setAttribute("aria-valuenow", "0");
  const fill = el("div", FILL);
  track.appendChild(fill);

  const stageStrip = el("ol", STAGE_LIST);
  const stageNodes = stageKeys.map((key) => {
    const li = el("li", STAGE_TODO, translate(key));
    stageStrip.appendChild(li);
    return li;
  });

  const hintLine = el("p", NOTE);

  let terminalOpen = initialOpen !== false;
  const termWrap = el("div", TERM_WRAP);
  const termHead = el("div", TERM_HEAD);
  const termTitle = el("p", TERM_TITLE);
  const termHeading = el("span", "", translate("classes.live_terminal"));
  const termCount = el("span", "font-mono text-xs text-muted", "");
  termTitle.append(termHeading, termCount);

  const toggleBtn = el("button", TERM_TOGGLE);
  toggleBtn.type = "button";

  const consoleBox = el("div", TERM_BOX);
  const syncToggle = () => {
    toggleBtn.setAttribute("aria-expanded", terminalOpen ? "true" : "false");
    toggleBtn.textContent = terminalOpen
      ? translate("classes.live_terminal_hide")
      : translate("classes.live_terminal_show");
    consoleBox.classList.toggle("hidden", !terminalOpen);
    if (terminalOpen) consoleBox.scrollTop = consoleBox.scrollHeight;
  };
  toggleBtn.addEventListener("click", () => {
    terminalOpen = !terminalOpen;
    syncToggle();
    if (onToggle) onToggle(terminalOpen);
  });
  syncToggle();

  termHead.append(termTitle, toggleBtn);
  termWrap.append(termHead, consoleBox);
  wrap.append(topRow, track, stageStrip, hintLine, termWrap);

  let lastLinesKey = null;

  const update = ({ stepText, percent, stageIndex, hintText, elapsedSeconds, lines } = {}) => {
    const cleanStep = String(stepText ?? "").trim();
    const pct = Math.max(0, Math.min(100, Math.round(Number(percent) || 0)));
    const idx = Math.max(0, Math.min(stageKeys.length - 1, Number(stageIndex) || 0));

    stepLabel.textContent = cleanStep;
    elapsedLabel.textContent = Number(elapsedSeconds) > 0
      ? translate("classes.elapsed_time", { time: formatElapsed(elapsedSeconds) })
      : "";
    pctLabel.textContent = `${pct}%`;
    track.setAttribute("aria-valuenow", String(pct));
    fill.style.width = `${pct}%`;

    stageNodes.forEach((li, i) => {
      const label = translate(stageKeys[i]);
      if (i < idx) {
        li.className = STAGE_DONE;
        li.textContent = `✓ ${label}`;
      } else if (i === idx) {
        li.className = STAGE_ACTIVE;
        li.textContent = label;
      } else {
        li.className = STAGE_TODO;
        li.textContent = label;
      }
    });

    hintLine.textContent = hintText ?? "";

    const list = Array.isArray(lines) ? lines : [];
    termCount.textContent = list.length ? translate("classes.live_terminal_count", { count: list.length }) : "";
    const key = list.join("\n");
    if (key !== lastLinesKey) {
      const wasEmpty = lastLinesKey === null || lastLinesKey === "";
      const nearBottom = consoleBox.scrollHeight - consoleBox.clientHeight - consoleBox.scrollTop < 24;
      lastLinesKey = key;
      if (list.length) {
        consoleBox.replaceChildren(...list.map((line) => el("p", TERM_LINE, line)));
      } else {
        consoleBox.replaceChildren(el("p", TERM_EMPTY, translate("classes.live_terminal_empty")));
      }
      if (terminalOpen && (nearBottom || wasEmpty)) {
        consoleBox.scrollTop = consoleBox.scrollHeight;
      }
    }
  };

  return { node: wrap, update };
}
