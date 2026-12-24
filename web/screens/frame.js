// The frame the screens share (the menu's screens, Profile and the companion's panels in it, and the session's column):
// the centred column, the heading row and its title, the headings of a card and of a part of a card, the texts of
// notes, plain lines and failures, a row of tags and a row of buttons. Every class is written out whole (Tailwind finds
// them by scanning this file); a screen adds only what is its own.
import { el } from "../ui.js";
import { card } from "../components/card.js";
import { FOCUS_RING } from "../components/classes.js";

// A screen's centred column. A long word anywhere in it (a status echoing the server's reason) wraps instead of
// pushing the page sideways, since overflow-wrap is inherited.
export const COLUMN = "mx-auto flex w-full min-w-0 max-w-[640px] flex-col gap-4 wrap-anywhere";
// A screen's title (h2), and its heading row: the title with the main action beside it.
export const TITLE = "m-0 text-xl font-semibold";
const HEAD = "flex flex-wrap items-center justify-between gap-x-4 gap-y-2";
// The heading of a card that is a section of the screen (Profile's sections, "Your sounds").
export const HEADING = "m-0 text-lg font-semibold";
// The title of a card that is an item of a list (a lesson, a project, a story).
export const CARD_TITLE = "m-0 min-w-0 text-base font-semibold wrap-anywhere";
// The heading row of a card that is an item of a list: its title and, at the other end, what goes beside it (tags, a
// button), which wraps under the title when it does not fit. Each card adds how they align (items-start, items-center).
export const CARD_HEAD = "flex flex-wrap justify-between gap-2";
// A part of a card (a project's sources, a draft's key points, the companion's memories…): a small heading over its
// rows. Also any small stack of rows, such as an input over its buttons.
export const SECTION = "flex min-w-0 flex-col gap-2";
export const SECTION_TITLE = "m-0 text-sm font-semibold text-text";
export const NOTE = "m-0 text-sm text-muted wrap-anywhere";
export const TEXT = "m-0 text-sm text-text wrap-anywhere";
// A plain line that stands out (a question, a key phrase, the natural way to say it).
export const STRONG = "m-0 text-sm font-semibold wrap-anywhere";
export const FAILURE = "m-0 text-sm text-bad wrap-anywhere";
export const ROW = "flex flex-wrap items-center gap-2";
export const TAGS = "flex flex-wrap gap-2";
// A link to an official page (or to a package's page), on the classes screen and in a class's panel: accent text,
// underlined, with the focus ring and a 44 px tall hit area.
export const DOC_LINK = "inline-flex min-h-11 max-w-full items-center rounded-sm text-sm font-medium "
  + `text-accent-strong underline underline-offset-2 wrap-anywhere hover:decoration-2 ${FOCUS_RING}`;
// The session's column (the feedback cards, the report, the results, the lesson's card, the story's help and "Practice
// your words") uses the frame's texts too, and these two: the small heading of a part of one of its cards (Correction,
// Pronunciation, Steps…), uppercase and muted; and an inset on the page's tone inside a card (a correction, a question
// of the report, a key phrase), since a card never goes inside another one. INSET_SHAPE is an inset without its tone,
// for one of another tone (a warning, on soft red).
export const LABEL = "m-0 text-xs font-semibold uppercase tracking-wide text-muted";
export const INSET_SHAPE = "flex min-w-0 flex-col gap-1 rounded-[10px] px-3 py-2 wrap-anywhere";
export const INSET = `${INSET_SHAPE} bg-bg`;

// The heading row: the title with its main action (the only primary button there) beside it.
export function headRow(title, action) {
  const head = el("div", HEAD);
  head.append(el("h2", TITLE, title), action);
  return head;
}

// A screen that is a single card (Conversation, Interview): a card as wide as the column, centred.
export function screenCard() {
  const node = card();
  node.classList.add("mx-auto", "w-full", "max-w-[640px]", "gap-4");
  return node;
}

// A row of buttons that do not stretch.
export function buttonRow(...buttons) {
  const row = el("div", ROW);
  row.append(...buttons);
  return row;
}
