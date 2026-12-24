// The interview tab: the interviewer and the kind of interview (from interview.yaml), the number of questions and
// immersion mode.
import { t } from "../i18n.js";
import { $, el, notInitialized } from "../ui.js";
import { button } from "../components/button.js";
import { CHECK_ROW, CHECKBOX, FOCUS_RING } from "../components/classes.js";
import { field, select } from "../components/field.js";
import { NOTE, screenCard, TITLE } from "./frame.js";

// Set by initInterview.
let startSession = notInitialized("initInterview");

// Builds the tab in a centred card. The interviewers and the kinds of interview are filled in by initInterview.
export function mountInterview(panel) {
  const questions = el("input", "block w-full min-w-0 min-h-11 rounded-[10px] border-0 bg-bg px-3 py-2 text-base "
    + `text-text ${FOCUS_RING}`);
  questions.id = "questions";
  questions.type = "number";
  questions.min = "3";
  questions.max = "8";
  questions.value = "5";
  const immersion = el("input", CHECKBOX);
  immersion.id = "immersion";
  immersion.type = "checkbox";
  immersion.checked = true;
  const immersionRow = el("label", CHECK_ROW);
  immersionRow.append(immersion, document.createTextNode(t("interview.immersion")));
  const warning = el("p", NOTE, t("interview.profile_warning"));
  warning.classList.add("hidden");
  warning.id = "profile-warning";
  const column = screenCard();
  column.append(
    el("h2", TITLE, t("interview.title")),
    field({ label: t("interview.interviewer"), control: select({ id: "persona" }) }),
    field({ label: t("interview.kind"), control: select({ id: "interview-kind" }) }),
    field({ label: t("interview.questions"), control: questions, hint: t("interview.questions_hint") }),
    immersionRow,
    warning,
    button({ label: t("interview.start"), variant: "primary", id: "interview-btn" }),
  );
  panel.append(column);
}

function questionCount() {
  const n = Number.parseInt($("questions").value, 10);
  return Number.isNaN(n) ? 5 : Math.min(8, Math.max(3, n));
}

function fillSelect(node, items) {
  node.replaceChildren(...items.map((item) => {
    const option = el("option", "", item.label);
    option.value = item.id;
    return option;
  }));
}

// Registers the start button and loads the interviewers and the kinds of interview.
export function initInterview(callbacks) {
  ({ startSession } = callbacks);
  $("interview-btn").addEventListener("click", () => {
    const questions = questionCount();
    $("questions").value = String(questions);
    const interview = { persona: $("persona").value, kind: $("interview-kind").value, questions };
    startSession({ type: "start", mode: "interview", interview }, "interview", $("immersion").checked, questions);
  });

  fetch("/api/interview-options")
    .then(async (r) => {
      const options = await r.json();
      if (!r.ok) throw new Error(options.detail || t("ui.error_status", { status: r.status }));
      fillSelect($("persona"), options.personas);
      fillSelect($("interview-kind"), options.types);
    })
    .catch((err) => {
      $("interview-btn").disabled = true;
      $("warnings").textContent = t("interview.options_failed", { message: err.message });
    });
}

// The hint that asks for a profile, so that the questions are about the candidate's experience.
export function setProfileWarning(visible) {
  $("profile-warning").classList.toggle("hidden", !visible);
}
