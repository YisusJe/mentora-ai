// Shared pure helpers and DOM renderers for programming class evaluations and the unlocked reference solution,
// used both inside the class session panel (web/session/class-panel.js) and on the Classes tab (web/screens/classes.js).
import { el } from "./ui.js";
import { tag } from "./components/tag.js";
import { DOC_LINK, INSET, LABEL, NOTE, ROW, SECTION, STRONG, TEXT } from "./screens/frame.js";

const BOX = "flex min-w-0 flex-col gap-3";
const LIST = "m-0 list-disc space-y-1 pl-5 text-sm text-text";
const IMP_LIST = "flex min-w-0 flex-col gap-2";
const CODE_BOX = "shrink-0 m-0 overflow-x-auto rounded-[10px] bg-bg px-3 py-2 font-mono text-xs leading-relaxed text-text";
const CAPPED_NOTE = "m-0 text-sm font-medium text-bad wrap-anywhere";
const FILE_PATH = "m-0 font-mono text-xs font-semibold text-text wrap-anywhere";
const PROGRESS_BOX = "hidden flex min-w-0 flex-col gap-2 rounded-[10px] border border-line bg-bg px-3 py-2.5";
const PROGRESS_TOP = "flex min-w-0 items-center justify-between gap-2";
const PROGRESS_STEP = "m-0 min-w-0 text-sm font-medium text-text wrap-anywhere";
const PROGRESS_PCT = "shrink-0 font-mono text-xs text-muted";
const PROGRESS_TRACK = "eval-progress-bar h-2 overflow-hidden rounded-full bg-line";
const PROGRESS_FILL = "h-full rounded-full bg-accent transition-[width] duration-300 animate-pulse";
const STAGE_LIST = "m-0 flex list-none flex-wrap gap-x-3 gap-y-1 p-0 text-xs";
const STAGE_DONE = "text-text";
const STAGE_ACTIVE = "font-semibold text-accent";
const STAGE_TODO = "text-muted";
const STAGE_KEYS = [
  "class.eval_stage_env",
  "class.eval_stage_tests",
  "class.eval_stage_review",
  "class.eval_stage_save",
];
const STAGE_HINT_KEYS = [
  "class.eval_hint_env",
  "class.eval_hint_tests",
  "class.eval_hint_review",
  "class.eval_hint_save",
];
const REVIEWER_CMD_MAX = 90;

export function formatScore(score, translate) {
  return translate("class.review_score", { score });
}

export function formatChecks(checks, translate) {
  const params = { passed: checks?.passed ?? 0, total: checks?.total ?? 0, error: checks?.error ?? "" };
  return checks?.error ? translate("class.review_checks_failed", params) : translate("class.review_checks", params);
}

export function isSafeDocUrl(url) {
  return typeof url === "string" && url.startsWith("https://");
}

// First class across all courses whose background evaluation is running right now, or null.
export function evaluatingClass(technologies) {
  for (const tech of technologies) {
    const found = (tech.course?.classes ?? []).find((cls) => cls.eval_status === "running");
    if (found) return found;
  }
  return null;
}

const EVAL_STAGE_PERCENTS = {
  prepare: 15,
  services: 30,
  tests: 50,
  reviewing: 75,
  retrying: 88,
  saving: 95,
};

export function evalProgressPercent(stepText, stage) {
  const code = String(stage ?? "").trim().toLowerCase();
  if (Object.hasOwn(EVAL_STAGE_PERCENTS, code)) return EVAL_STAGE_PERCENTS[code];
  const s = String(stepText ?? "");
  if (/guardando|saving/i.test(s)) return 95;
  if (/ajusta|retry|format/i.test(s)) return 88;
  if (/revisa|review/i.test(s)) return 75;
  if (/tests/i.test(s)) return 50;
  if (/servicios|services/i.test(s)) return 30;
  return 15;
}

export function evalProgressStage(stepText, stage) {
  const pct = evalProgressPercent(stepText, stage);
  if (pct <= 35) return 0;
  if (pct <= 55) return 1;
  if (pct <= 90) return 2;
  return 3;
}

export function latestReviewerCommand(cmdList) {
  if (!Array.isArray(cmdList)) return "";
  for (let i = cmdList.length - 1; i >= 0; i -= 1) {
    const entry = cmdList[i];
    if (entry?.role !== "reviewer") continue;
    const raw = String(entry.detail ?? "").trim();
    if (!raw) continue;
    const chars = [...raw];
    return chars.length > REVIEWER_CMD_MAX ? `${chars.slice(0, REVIEWER_CMD_MAX - 1).join("")}…` : raw;
  }
  return "";
}

export function createEvalProgress(translate) {
  const wrap = el("div", PROGRESS_BOX);
  const topRow = el("div", PROGRESS_TOP);
  const stepLabel = el("p", PROGRESS_STEP);
  stepLabel.setAttribute("aria-live", "polite");
  const pctLabel = el("span", PROGRESS_PCT);
  topRow.append(stepLabel, pctLabel);

  const track = el("div", PROGRESS_TRACK);
  track.setAttribute("role", "progressbar");
  track.setAttribute("aria-label", translate("class.eval_progress_label"));
  track.setAttribute("aria-valuemin", "0");
  track.setAttribute("aria-valuemax", "100");
  track.setAttribute("aria-valuenow", "0");
  const fill = el("div", PROGRESS_FILL);
  track.appendChild(fill);

  const stageStrip = el("ol", STAGE_LIST);
  const stageNodes = STAGE_KEYS.map((key) => {
    const li = el("li", STAGE_TODO, translate(key));
    stageStrip.appendChild(li);
    return li;
  });

  const detailLine = el("p", NOTE);
  wrap.append(topRow, track, stageStrip, detailLine);

  const update = ({ running, step, stage, commands: cmdList } = {}) => {
    const active = running === true;
    wrap.classList.toggle("hidden", !active);
    if (!active) {
      stepLabel.textContent = "";
      pctLabel.textContent = "";
      detailLine.textContent = "";
      track.setAttribute("aria-valuenow", "0");
      fill.style.width = "0%";
      return;
    }
    const cleanStep = String(step ?? "").trim();
    const pct = evalProgressPercent(cleanStep, stage);
    const stageIdx = evalProgressStage(cleanStep, stage);
    stepLabel.textContent = translate("class.evaluating", { step: cleanStep });
    pctLabel.textContent = `${pct}%`;
    track.setAttribute("aria-valuenow", String(pct));
    fill.style.width = `${pct}%`;

    stageNodes.forEach((li, i) => {
      const label = translate(STAGE_KEYS[i]);
      if (i < stageIdx) {
        li.className = STAGE_DONE;
        li.textContent = `✓ ${label}`;
      } else if (i === stageIdx) {
        li.className = STAGE_ACTIVE;
        li.textContent = label;
      } else {
        li.className = STAGE_TODO;
        li.textContent = label;
      }
    });

    const lastCmd = stageIdx === 2 ? latestReviewerCommand(cmdList) : "";
    detailLine.textContent = lastCmd
      ? translate("class.eval_last_command", { command: lastCmd })
      : translate(STAGE_HINT_KEYS[stageIdx]);
  };

  return { node: wrap, update };
}

function section(title, ...children) {
  const node = el("div", SECTION);
  node.append(el("h5", LABEL, title), ...children);
  return node;
}

export function renderEvaluation(ev, translate) {
  const review = ev?.review ?? {};
  const box = el("div", BOX);
  const head = el("div", ROW);
  head.append(
    tag(formatScore(review.score ?? ev.score, translate), review.passed ? "accent" : "neutral"),
    tag(translate(review.passed ? "class.review_passed" : "class.review_not_passed"), review.passed ? "accent" : "neutral"),
  );
  if (review.checks) head.append(el("span", NOTE, formatChecks(review.checks, translate)));
  box.append(head);

  if (review.score_capped) box.append(el("p", CAPPED_NOTE, translate("class.review_capped")));
  if (review.summary) box.append(section(translate("class.review_summary"), el("p", TEXT, review.summary)));

  const strengths = Array.isArray(review.strengths) ? review.strengths : [];
  if (strengths.length) {
    const list = el("ul", LIST);
    for (const item of strengths) list.append(el("li", "", item));
    box.append(section(translate("class.review_strengths"), list));
  }

  const improvements = Array.isArray(review.improvements) ? review.improvements : [];
  if (improvements.length) {
    const list = el("div", IMP_LIST);
    for (const imp of improvements) {
      const entry = el("div", INSET);
      const loc = imp.lines ? `${imp.file} (${imp.lines})` : String(imp.file ?? "");
      entry.append(el("p", FILE_PATH, loc), el("p", STRONG, imp.change ?? ""), el("p", TEXT, imp.why ?? ""));
      if (isSafeDocUrl(imp.doc_url)) {
        const link = el("a", DOC_LINK, translate("class.review_doc_link"));
        link.href = imp.doc_url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        entry.append(link);
      }
      list.append(entry);
    }
    box.append(section(translate("class.review_improvements"), list));
  }

  if (review.technique) {
    const nodes = [el("p", TEXT, review.technique.note ?? "")];
    if (review.technique.better) {
      nodes.push(el("p", STRONG, translate("class.review_better_technique", { better: review.technique.better })));
    }
    box.append(section(translate("class.review_technique"), ...nodes));
  }

  if (review.next_step) box.append(section(translate("class.review_next_step"), el("p", TEXT, review.next_step)));
  return box;
}

export function renderSolutionBox(files, translate) {
  const box = el("div", BOX);
  box.append(el("h5", LABEL, translate("class.solution_title")));
  const items = Array.isArray(files) ? files : [];
  if (!items.length) {
    box.append(el("p", NOTE, translate("class.solution_empty")));
    return box;
  }
  for (const file of items) {
    const item = el("div", SECTION);
    item.append(el("p", FILE_PATH, file.path ?? ""));
    const pre = el("pre", CODE_BOX);
    pre.append(el("code", "", file.content ?? ""));
    item.append(pre);
    box.append(item);
  }
  return box;
}
