// Pure helpers of the classes screen (no DOM): the route's summary, moving a class, the labels of the official pages
// and what a course in `start` does next. node --test checks them. routeSummary takes the translator as its last
// argument, so this module imports nothing.

// "3 of 12 passed"; "no classes yet" while the route has none.
export function routeSummary(course, t) {
  if (!course.total) return t("classes.summary_empty");
  return t("classes.summary", { passed: course.passed, total: course.total });
}

// The ids with class `id` moved `delta` places (-1 up, 1 down). A new list; the same order if it cannot move.
export function moveClass(ids, id, delta) {
  const from = ids.indexOf(id);
  const to = from + delta;
  if (from < 0 || to < 0 || to >= ids.length) return [...ids];
  const result = [...ids];
  [result[from], result[to]] = [result[to], result[from]];
  return result;
}

// "docs.nestjs.com/guards": the text of a link to an official page. If it is not an address, as it is.
export function docLabel(url) {
  try {
    const parsed = new URL(url);
    return `${parsed.host}${parsed.pathname}`.replace(/\/+$/, "");
  } catch {
    return url;
  }
}

// What the card of a course in `start` does. Its next step spends the subscription, so it only launches by itself in a
// course just created in this page ("launch"). One that was already in `start` when the screen loaded (after a
// failure and a reload, or a reload during the call) waits for "Continue" ("continue"), and one launched here that
// failed, for "Retry" ("retry"). With a request in progress, nothing ("wait").
export function startStep({ busy, created, launched }) {
  if (busy) return "wait";
  if (launched) return "retry";
  return created ? "launch" : "continue";
}

// Another route is only proposed while every class is still pending (the API does not redo a started route); with no
// classes, too.
export function canRebuild(course) {
  return course.classes.every((c) => c.status === "pending");
}
