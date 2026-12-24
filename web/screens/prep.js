// Pure helpers of a class's preparation on the classes screen (no DOM): its status line, whether it can be prepared or
// removed, the class being prepared in the whole app and a line of its command log. node --test checks them. The ones
// that write text take the translator as their last argument, so this module imports nothing.

// How often the screen asks for the class being prepared, and how much of a command a line of the log shows.
export const POLL_MS = 3000;
export const COMMAND_DETAIL_MAX = 120;

// "Preparing… <step>", "Ready · <folder>", "Preparation failed: <reason>" or "Asks for a package: <name>"; a pending
// class (or one in any other status) has no line.
export function statusLine(cls, t) {
  if (cls.eval_status === "running") return t("classes.status_evaluating", { step: cls.eval_step ?? "" });
  if (cls.eval_status === "failed") return t("classes.status_eval_failed", { error: cls.eval_error ?? "" });
  if (cls.status === "preparing") return t("classes.status_preparing", { step: cls.prep_step });
  if (cls.status === "ready") return t("classes.status_ready", { folder: cls.folder });
  if (cls.status === "passed") return t("classes.status_passed", { folder: cls.folder });
  if (cls.status === "failed_prep") return t("classes.status_failed", { error: cls.prep_error });
  if (cls.status === "needs_approval") {
    return t("classes.status_needs_package", { name: cls.pending_package?.name ?? "" });
  }
  return "";
}

// A pending class, or one whose preparation failed, can be prepared while no class of the app is being prepared (only
// one at a time in the whole app, not per course) and Docker answers.
export function canPrepare(cls, { anyPreparing, dockerProblem }) {
  return (cls.status === "pending" || cls.status === "failed_prep") && !anyPreparing && !dockerProblem;
}

// "Prepare", or "Prepare again" after a failed preparation.
export function prepareLabel(cls, t) {
  return cls.status === "failed_prep" ? t("classes.prepare_again") : t("classes.prepare");
}

// The first class being prepared in any course, or null.
export function preparingClass(technologies) {
  for (const tech of technologies) {
    const found = (tech.course?.classes ?? []).find((cls) => cls.status === "preparing");
    if (found) return found;
  }
  return null;
}

// The statuses the API removes a class in (app/store/courses.py, REMOVABLE_STATUSES).
export function canRemove(cls) {
  return cls.status === "pending" || cls.status === "failed_prep" || cls.status === "needs_approval";
}

// The text cut to `max` characters (whole code points), the last one "…" when it is cut.
function capped(text, max) {
  const chars = [...text];
  return chars.length > max ? `${chars.slice(0, max - 1).join("")}…` : text;
}

// A line of the command log: "✓ npm test · 12 s". The mark says, in this order, that the command was refused, cut off
// for taking too long, succeeded (exit code 0) or failed.
export function commandLine(entry, t) {
  let mark;
  if (entry.refused) mark = t("classes.command_refused");
  else if (entry.timed_out) mark = t("classes.command_timeout");
  else if (entry.exit_code === 0) mark = t("classes.command_ok");
  else mark = t("classes.command_failed");
  const detail = capped(String(entry.detail ?? ""), COMMAND_DETAIL_MAX);
  return t("classes.command_line", { mark, detail, seconds: Math.round(Number(entry.seconds) || 0) });
}
