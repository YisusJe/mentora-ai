// The summary of a turn's feedback and the tag that shows it under the learner's bubble. On narrow screens the turns'
// cards are in the bottom sheet (layout.js): the tag says what the card holds ("1 correction · 1 sound") and tapping it
// opens that card. From medium up the cards are in the column beside the chat, so the tag is hidden there.
import { t } from "../i18n.js";
import { button } from "../components/button.js";
import { icon } from "../components/icons.js";

const count = (list) => (Array.isArray(list) ? list.length : 0);

// What the `feedback` event of a turn holds: its corrections, its measured sounds and its warnings (what is missing
// counts 0), and whether the Coach failed (`error`).
export function feedbackSummary(ev) {
  return {
    corrections: count(ev.feedback?.corrections),
    sounds: count(ev.pronunciation?.issues),
    warnings: count(ev.feedback?.warnings),
    failed: Boolean(ev.error),
  };
}

// The tag's text: "Analyzing…" until the feedback arrives (`summary` null), then the counts (the warnings only if there
// are some), "No corrections" when everything is 0, or that the feedback is not available.
export function summaryText(summary) {
  if (!summary) return t("session.analyzing");
  if (summary.failed) return t("session.tag_failed");
  const { corrections, sounds, warnings } = summary;
  if (corrections === 0 && sounds === 0 && warnings === 0) return t("session.tag_none");
  const params = {
    corrections: t("session.tag_corrections", { count: corrections }),
    sounds: t("session.tag_sounds", { count: sounds }),
  };
  if (warnings === 0) return t("session.tag_summary", params);
  return t("session.tag_summary_warnings", { ...params, warnings: t("session.tag_warnings", { count: warnings }) });
}

// The tag of a turn: a small tonal button on the right, under the bubble, only below medium. `onOpen(node)` opens the
// turn's card (the tag is the sheet's opener, where the focus goes back). In immersion it is created `hidden`, until
// the feedback is revealed. `set(summary)` repaints it with feedbackSummary's counts (null: analyzing again).
export function summaryTag({ hidden, onOpen }) {
  const node = button({ label: "", icon: "lightbulb", size: "sm", onClick: () => onOpen(node) });
  node.classList.add("-mt-1", "self-end", "md:hidden");
  node.setAttribute("aria-haspopup", "dialog");
  if (hidden) node.classList.add("hidden");
  const set = (summary) => {
    const text = summaryText(summary);
    node.replaceChildren(icon("lightbulb", { size: 16 }), text);
    node.setAttribute("aria-label", t("session.tag_open", { summary: text }));
  };
  set(null);
  return { node, set };
}
