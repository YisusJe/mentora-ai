// The conversation tab: a free conversation with the companion, on an optional topic.
import { t } from "../i18n.js";
import { $, el, notInitialized } from "../ui.js";
import { button } from "../components/button.js";
import { field, textInput } from "../components/field.js";
import { screenCard, TITLE } from "./frame.js";

// Set by initConversation.
let startSession = notInitialized("initConversation");

// Builds the tab: the optional topic and the start button, in a centred card.
export function mountConversation(panel) {
  const column = screenCard();
  column.append(
    el("h2", TITLE, t("conversation.title")),
    field({
      label: t("conversation.topic"),
      control: textInput({ id: "topic", placeholder: t("conversation.topic_placeholder") }),
    }),
    button({ label: t("conversation.start"), variant: "primary", id: "start-btn" }),
  );
  panel.append(column);
}

export function initConversation(callbacks) {
  ({ startSession } = callbacks);
  $("start-btn").addEventListener("click", () => {
    startSession({ type: "start", mode: "conversation", topic: $("topic").value }, "conversation", false, 0);
  });
}
