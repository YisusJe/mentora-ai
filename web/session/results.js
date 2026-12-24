// What a session shows besides the turns: the lesson card, the help of a story round, the report or result at the end
// and, while one of them is being prepared, a card that says so.
import { t } from "../i18n.js";
import { $, el } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { FOCUS_RING } from "../components/classes.js";
import { tag } from "../components/tag.js";
import { FAILURE, HEADING, INSET, LABEL, NOTE, SECTION, STRONG, TEXT } from "../screens/frame.js";
import { state } from "./state.js";
import { playExample } from "./audio.js";
import { showProgress } from "./chat.js";
import { phraseBox, warningLines } from "./feedback.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the shared ones are in frame.js). Lists
// in the cards' text size, bulleted or numbered; a result's score, large in the accent; the parts of a story's
// structure as tags in a row; and the story's help, large enough to read while talking, with the parts that open and
// close (the summary's marker stays: it is a list item).
const BULLETS = "m-0 list-disc space-y-1 pl-5 text-sm wrap-anywhere";
const NUMBERS = "m-0 list-decimal space-y-1 pl-5 text-sm wrap-anywhere";
const SCORE = "m-0 text-lg font-bold text-accent-strong";
const STRUCTURE = "m-0 flex list-none flex-wrap gap-2 p-0";
const POINTS = "m-0 list-decimal space-y-1 pl-6 text-lg leading-relaxed wrap-anywhere";
const HELP_TEXT = "m-0 text-base leading-relaxed wrap-anywhere";
const HELP_LIST = "m-0 list-disc space-y-1 pl-5 text-base leading-relaxed wrap-anywhere";
const DISCLOSURE = "min-w-0";
const SUMMARY = `cursor-pointer rounded-[10px] py-2.5 font-semibold text-accent-strong ${FOCUS_RING}`;
const DISCLOSED = "flex min-w-0 flex-col gap-2 pb-1";

// A part of a card under its small heading (the cards' titles are h3).
function part(title, ...nodes) {
  const node = el("div", SECTION);
  node.append(el("h4", LABEL, title), ...nodes);
  return node;
}

function addList(parent, title, items) {
  if (!items || items.length === 0) return;
  const list = el("ul", BULLETS);
  for (const item of items) list.appendChild(el("li", "", item));
  parent.appendChild(part(title, list));
}

// A result's card with its title and, if the server sent one, why it failed or what it could not save.
function resultCard(title, failure) {
  const node = card();
  node.appendChild(el("h3", HEADING, title));
  if (failure) node.appendChild(el("p", FAILURE, failure));
  return node;
}

// While the lesson's card, the report or a result is being prepared: a card that says so (`pending` is the hook an
// error removes it by).
export function pendingCard(text) {
  const node = card();
  node.classList.add("pending");
  node.appendChild(el("p", NOTE, text));
  return node;
}

// A question of the interview, on an inset: what was asked, how it went, the story used (or the one that would have
// fitted), the warnings and a model answer.
function questionBox(q, i) {
  const item = el("div", INSET);
  item.appendChild(el("p", STRONG, `${i + 1}. ${q.question}`));
  if (q.summary) item.appendChild(el("p", TEXT, q.summary));
  item.appendChild(el("p", TEXT, q.verdict));
  if (q.story) item.appendChild(el("p", STRONG, t("report.story_used", { story: q.story })));
  else if (q.better_story) {
    item.appendChild(el("p", STRONG, t("report.better_story", { story: q.better_story })));
  }
  item.append(...warningLines(q.warnings));
  item.appendChild(el("p", `${LABEL} pt-1`, t("report.model_answer")));
  item.appendChild(el("p", TEXT, q.model_answer));
  return item;
}

export function renderReport(ev) {
  const r = ev.report;
  if (!r) {
    $("report-box").replaceChildren(resultCard(t("report.title"), ev.error || t("report.failed")));
    return;
  }
  const report = resultCard(t("report.title"), ev.warning);
  report.appendChild(el("p", TEXT, r.overall));
  const s = r.scores;
  report.appendChild(el("p", NOTE,
    t("report.scores", { content: s.content, structure: s.structure, english: s.english, fluency: s.fluency })));
  addList(report, t("report.strengths"), r.strengths);
  addList(report, t("report.improvements"), r.improvements);
  if (r.questions.length > 0) report.appendChild(part(t("report.by_question"), ...r.questions.map(questionBox)));
  if (r.native_phrases.length > 0) {
    report.appendChild(part(t("session.native_version"),
      ...r.native_phrases.map((p) => phraseBox({ yours: p.yours, natural: p.native }))));
  }
  addList(report, t("report.next_steps"), r.next_steps);
  $("report-box").replaceChildren(report);
}

export function renderLessonCard(ev) {
  const c = ev.card;
  const lesson = card();
  lesson.append(el("h3", `${HEADING} wrap-anywhere`, ev.title), el("p", TEXT, c.explanation));
  const steps = el("ol", NUMBERS);
  for (const step of c.steps) steps.appendChild(el("li", "", step));
  lesson.appendChild(part(t("lesson.steps"), steps));
  if (c.key_phrases.length > 0) {
    lesson.appendChild(part(t("lesson.key_phrases"), ...c.key_phrases.map((p) => {
      const box = el("div", INSET);
      box.append(el("p", STRONG, p.phrase), el("p", NOTE, p.use));
      return box;
    })));
  }
  const example = [el("p", STRONG, c.example_question), el("p", TEXT, c.example_answer)];
  if (ev.example_audio_b64) {
    const play = button({ label: t("lesson.play_example"), size: "sm",
      onClick: () => playExample(ev.example_audio_b64, ev.mime, ev.example_visemes) });
    play.classList.add("self-start");
    example.push(play);
  } else {
    example.push(el("p", NOTE, t("lesson.no_example_audio")));
  }
  lesson.appendChild(part(t("lesson.example"), ...example));
  $("lesson-box").replaceChildren(lesson);
}

export function renderLessonResult(ev) {
  const r = ev.result;
  if (!r) {
    $("report-box").replaceChildren(resultCard(t("lesson.result_title"), ev.error || t("lesson.result_failed")));
    return;
  }
  const result = resultCard(t("lesson.result_title"), ev.warning);
  result.append(el("p", SCORE, t("session.score", { score: r.score })), el("p", TEXT, r.summary),
    part(t("session.next_time"), el("p", TEXT, r.next_tip)));
  $("report-box").replaceChildren(result);
}

// The parts of a story's structure, in order: the key of the result's `structure` and its label.
function structureLabels() {
  return [
    ["situation", t("round.structure_situation")],
    ["role", t("round.structure_role")],
    ["action", t("round.structure_action")],
    ["result", t("round.structure_result")],
    ["next", t("round.structure_next")],
  ];
}

function storyLevelLine(level) {
  if (level.after >= 20) return t("round.ready");
  const gain = `${level.delta >= 0 ? "+" : ""}${level.delta}`;
  const params = { before: level.before, after: level.after, gain };
  return level.help_opened ? t("round.level_halved", params) : t("round.level", params);
}

export function renderStoryResult(ev) {
  const r = ev.result;
  if (!r) {
    $("report-box").replaceChildren(resultCard(t("round.result_title"), ev.error || t("round.result_failed")));
    return;
  }
  const result = resultCard(t("round.result_title"), ev.warning);
  result.append(el("p", SCORE, t("session.score", { score: r.score })), el("p", TEXT, r.summary));
  const structure = el("ul", STRUCTURE);
  for (const [key, label] of structureLabels()) {
    const done = Boolean(r.structure && r.structure[key]);
    const item = el("li");
    item.appendChild(tag(`${done ? "✓" : "✗"} ${label}`, done ? "ok" : "bad"));
    structure.appendChild(item);
  }
  result.appendChild(structure);
  result.append(...warningLines(r.warnings));
  result.appendChild(part(t("session.next_time"), el("p", TEXT, r.next_tip)));
  if (ev.level) {
    const level = tag(storyLevelLine(ev.level), ev.level.after >= 20 ? "ok" : "accent");
    level.classList.add("self-start");
    result.appendChild(level);
  }
  $("report-box").replaceChildren(result);
}

// A part of the story's help that opens and closes (the English version, the terms), closed at first.
function disclosure(title, ...nodes) {
  const details = el("details", DISCLOSURE);
  const content = el("div", DISCLOSED);
  content.append(...nodes);
  details.append(el("summary", SUMMARY, title), content);
  return details;
}

// The round's help panel, by level: full (everything), cues (the cue words) or none (only the button).
export function renderStoryHelp(ev) {
  const help = card();
  const title = t("round.help_title", { title: ev.title, category: ev.category_label, level: ev.level });
  help.appendChild(el("h3", `${HEADING} wrap-anywhere`, title));
  const body = el("div", `${SECTION} empty:hidden`);
  help.appendChild(body);
  const fillPoints = (withText) => {
    const list = el("ol", POINTS);
    for (const p of ev.key_points) list.appendChild(el("li", "", withText ? p.text : p.cue));
    return list;
  };
  const fillFull = () => {
    body.replaceChildren(fillPoints(true));
    body.appendChild(disclosure(t("round.english"), el("p", HELP_TEXT, ev.english)));
    const termList = el("ul", HELP_LIST);
    for (const entry of ev.terms) termList.appendChild(el("li", "", `${entry.term}: ${entry.meaning}`));
    body.appendChild(disclosure(t("round.terms"), termList));
  };
  if (ev.help === "full") {
    fillFull();
  } else {
    if (ev.help === "cues") body.appendChild(fillPoints(false));
    const open = button({ label: t("round.show_points"), size: "sm", onClick: () => {
      fillFull();
      help.appendChild(el("p", NOTE, t("round.points_opened")));
      open.remove();
      if (state.ws && state.sessionOpen) state.ws.send(JSON.stringify({ type: "help_opened" }));
    } });
    open.classList.add("self-start");
    help.appendChild(open);
  }
  $("story-box").replaceChildren(help);
  showProgress(0, ev.total);
}
