// The lessons tab: the lessons of curriculum.yaml, with how often each one was practised and its last score.
import { t } from "../i18n.js";
import { $, el, notInitialized } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { tag } from "../components/tag.js";
import { CARD_TITLE, COLUMN, FAILURE, NOTE, TAGS, TITLE } from "./frame.js";

// Set by initLessons.
let startSession = notInitialized("initLessons");

// Builds the tab; the list is filled in by loadLessons.
export function mountLessons(panel) {
  const column = el("div", COLUMN);
  const list = el("div", "flex flex-col gap-3");
  list.id = "lesson-list";
  column.append(
    el("h2", TITLE, t("lessons.title")),
    el("p", NOTE, t("lessons.hint")),
    list,
  );
  panel.append(column);
}

export function initLessons(callbacks) {
  ({ startSession } = callbacks);
}

// The statistics of a lesson as tags: a neutral one if it was never practised, else how often and the last score.
function lessonStats(lesson) {
  if (!lesson.times_practiced) return [tag(t("lessons.not_practiced"))];
  const times = t("lessons.times", { count: lesson.times_practiced });
  const tags = [tag(t("lessons.practiced", { times }), "accent")];
  if (lesson.last_score !== null) tags.push(tag(t("lessons.last_score", { score: lesson.last_score }), "ok"));
  return tags;
}

function renderLessons(lessons) {
  $("lesson-list").replaceChildren(...lessons.map((lesson) => {
    const item = card();
    const stats = el("div", TAGS);
    stats.append(...lessonStats(lesson));
    const start = button({
      label: t("lessons.start"),
      variant: "tonal",
      onClick: () => {
        startSession({ type: "start", mode: "lesson", lesson: { id: lesson.id } }, "lesson", false, 0);
      },
    });
    start.classList.add("self-start");
    item.append(
      el("h3", CARD_TITLE, lesson.title),
      el("p", NOTE, lesson.objective),
      stats,
      start,
    );
    return item;
  }));
}

export function loadLessons() {
  fetch("/api/lessons")
    .then(async (r) => {
      const lessons = await r.json();
      if (!r.ok) throw new Error(lessons.detail || t("ui.error_status", { status: r.status }));
      renderLessons(lessons);
    })
    .catch((err) => {
      $("lesson-list").replaceChildren(el("p", FAILURE, t("lessons.load_failed", { message: err.message })));
    });
}
