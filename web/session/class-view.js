// Pure helpers of the class panel (no DOM): the label of where he is in the class, keeping a section inside the class
// and how many parts the companion says in a section. node --test checks them. The one that writes text takes the
// translator as its first argument, so this module imports nothing.
//
// A class has `total` sections, numbered from 0; the activity comes after the last one, as section `total`.

// "Section 2 of 5", or "Activity" after the last section.
export function sectionLabel(t, section, total) {
  return section === total ? t("class.activity") : t("class.section_of", { n: section + 1, total });
}

// A section between the first one and the activity; anything that is not a whole number is the first one.
export function clampSection(index, total) {
  if (!Number.isInteger(index)) return 0;
  return Math.min(Math.max(index, 0), total);
}

// The parts the companion says in a section: its introduction and then each paragraph of its narration (the `class`
// event counts them). The activity has one, its brief; a section whose count is broken has at least its introduction.
export function partsOf(ev, section) {
  const parts = section < ev.sections.length ? ev.sections[section]?.parts : 1;
  return Number.isInteger(parts) && parts > 0 ? parts : 1;
}

// How often the panel asks whether the learner's app is still running while it is (milliseconds),
// and how often it polls an active code evaluation.
export const APP_POLL_MS = 2000;
export const EVAL_POLL_MS = 2000;

// How far a box that scrolls (`view`, its visible rectangle) must scroll down (negative: up) for `item` (a rectangle
// inside it) to show whole: none if it already does; its bottom at the view's bottom if it is below; its top at the
// view's top if it is above, or if it is taller than the view (its beginning is what is read first).
export function scrollToShow(view, item) {
  if (item.bottom - item.top > view.bottom - view.top || item.top < view.top) return item.top - view.top;
  if (item.bottom > view.bottom) return item.bottom - view.bottom;
  return 0;
}

// Whether an address is the learner's app on this computer: http://localhost:<port> or http://127.0.0.1:<port>, as the
// server sends it. Anything else shows as text, never as a link.
export function isLocalAppUrl(url) {
  return typeof url === "string" && /^http:\/\/(localhost|127\.0\.0\.1):\d{1,5}\/?$/.test(url);
}
