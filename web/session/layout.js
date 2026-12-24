// Where the session's boxes go by the window's width. From medium up (860 px) the class panel goes above the chat (it
// is the class itself: read while talking, and wider than the column) and the feedback column beside the chat holds
// the rest, as it always did. On narrow screens:
// - the class panel, the story's help and the lesson's card go in a collapsible panel under the session bar (they are
//   read while talking: it never covers the microphone, the chat shrinks instead);
// - the report or the result, with "Practice your words", goes in the summary view, which takes the chat's place
//   while the session bar's switch is on "Summary";
// - the turns' cards go in a bottom sheet, which shows one turn at a time (its tag under the learner's bubble opens it).
// The same nodes move, with their ids: the session's modules keep references to them and to the cards inside them.
import { t } from "../i18n.js";
import { $ } from "../ui.js";
import { FOCUS_RING } from "../components/classes.js";
import { createCollapsible } from "../components/collapsible.js";
import { createSheet } from "../components/sheet.js";
import { state } from "./state.js";

// Narrow is the stylesheet's `max-md` (under its md breakpoint, 860 px in app.css), written the same way: a
// `(max-width: 859px)` would call a window 859.5 px wide (zoom, a fractional pixel ratio) wide while the styles call it
// narrow, and hide the column with every box still in it.
export const NARROW_QUERY = "(width < 860px)";

// Each box (placement's key) and its element's id, in the column's order.
const BOXES = [["classBox", "class-box"], ["storyBox", "story-box"], ["lessonBox", "lesson-box"],
  ["reportBox", "report-box"], ["feedbackList", "feedback-list"]];

// The container of each box: "top" (the chat column, right above the log), "aside" (the feedback column), "help" (the
// collapsible panel), "summary" (the summary view) or "sheet" (the bottom sheet).
export function placement(narrow) {
  if (!narrow) {
    return { classBox: "top", storyBox: "aside", lessonBox: "aside", reportBox: "aside", feedbackList: "aside" };
  }
  return { classBox: "help", storyBox: "help", lessonBox: "help", reportBox: "summary", feedbackList: "sheet" };
}

let query = null; // the narrow media query, once initLayout ran
let help = null; // the collapsible panel
let sheet = null; // the bottom sheet
let sheetTurn = null; // the turn whose card the sheet shows, while it is open
let feedbackOpen = true; // whether the feedback column is expanded on wide/medium screens
let questionsOpen = true; // whether the questions/chat area is expanded in class mode
let onSheetOpen = () => {};
let onQuestionsCollapse = () => {};

export function isNarrow() {
  return (query ?? window.matchMedia(NARROW_QUERY)).matches;
}

export function feedbackSheetOpen() {
  return sheet?.isOpen() ?? false;
}

export function questionsCollapsed() {
  return !questionsOpen;
}

function setFeedbackOpen(open) {
  feedbackOpen = Boolean(open);
  $("practice").dataset.feedback = feedbackOpen ? "open" : "collapsed";
  $("feedback-body").hidden = !feedbackOpen;
  $("feedback-rail").hidden = feedbackOpen;
  const toggle = $("feedback-collapse");
  const label = t(feedbackOpen ? "session.feedback_hide" : "session.feedback_show");
  toggle.setAttribute("aria-expanded", String(feedbackOpen));
  toggle.setAttribute("aria-label", label);
  toggle.setAttribute("title", label);
}

function setQuestionsOpen(open) {
  questionsOpen = Boolean(open);
  $("practice").dataset.questions = questionsOpen ? "open" : "collapsed";
  $("questions-toggle").setAttribute("aria-expanded", String(questionsOpen));
  if (!questionsOpen) onQuestionsCollapse();
}

// The sheet closed (also on to wide): every card shows again.
function showEveryCard() {
  sheetTurn = null;
  for (const turnCard of state.cards.values()) turnCard.hidden = false;
}

// Moves the boxes to their containers (and the immersion note: before the turns' cards in the column, above the chat
// when the column is not on screen). A box marks its place in `data-place`: in the panel and the sheet, which are
// cards already, the cards inside it lose their padding (shell.js). On to wide, the sheet closes first. What had the
// focus inside a box keeps it, if it can still be seen.
function place(narrow) {
  const focused = BOXES.some(([, id]) => $(id).contains(document.activeElement)) ? document.activeElement : null;
  if (!narrow) sheet.close();
  const where = placement(narrow);
  const into = { top: [], aside: [], help: [], summary: [], sheet: [] };
  for (const [name, id] of BOXES) {
    const box = $(id);
    box.dataset.place = where[name];
    into[where[name]].push(box);
  }
  const note = $("immersion-note");
  $("questions-bar").before(...into.top);
  $("feedback-body").replaceChildren(...into.aside);
  help.body.replaceChildren(...into.help);
  $("summary-view").replaceChildren(...into.summary);
  sheet.body.replaceChildren(...into.sheet);
  if (narrow) $("log").before(note);
  else $("feedback-list").before(note);
  if (focused && focused !== document.activeElement) focused.focus({ preventScroll: true });
}

// "Summary" or "Chat": on narrow screens the summary view takes the place of the help panel, the log and the talk bar
// (`data-view` on #practice; from medium up nothing depends on it).
function setView(view) {
  $("practice").dataset.view = view;
  $("summary-view").hidden = view !== "summary";
  $("view-summary").setAttribute("aria-pressed", String(view === "summary"));
  $("view-chat").setAttribute("aria-pressed", String(view === "chat"));
}

// Builds the help panel (under the session bar) and the sheet (in #practice), and places the boxes for the window's
// width, again each time it crosses 860 px. `onSheetOpen()` runs before the sheet opens (it is modal: a hold to talk
// does not go on behind it).
export function initLayout(callbacks = {}) {
  onSheetOpen = callbacks.onSheetOpen ?? onSheetOpen;
  onQuestionsCollapse = callbacks.onQuestionsCollapse ?? onQuestionsCollapse;
  help = createCollapsible({ title: t("session.help_lesson") });
  help.node.id = "help-panel";
  // When the window is short, the panel gives way (down to its toggle) before the talk bar leaves the screen, and long
  // help scrolls inside its body; on a tall one it takes at most about a third of the window, so the log keeps room.
  // A body that scrolls with nothing Tab can reach is a Tab stop (the browser's rule): it shows the focus ring.
  help.node.classList.add("min-h-11", "md:hidden", "max-md:in-data-[view=summary]:hidden");
  help.node.hidden = true;
  help.body.classList.add("min-h-0", "max-h-[35dvh]", "in-data-[questions=collapsed]:max-h-none",
    "in-data-[questions=collapsed]:flex-1", "overflow-y-auto", "overscroll-contain", ...FOCUS_RING.split(" "));
  $("session-bar").after(help.node);
  sheet = createSheet({ label: t("session.feedback_sheet"), onClose: showEveryCard });
  sheet.node.id = "feedback-sheet";
  $("practice").append(sheet.node);
  $("view-summary").addEventListener("click", () => setView("summary"));
  $("view-chat").addEventListener("click", () => setView("chat"));
  $("feedback-collapse").addEventListener("click", () => setFeedbackOpen(!feedbackOpen));
  $("questions-toggle").addEventListener("click", () => setQuestionsOpen(!questionsOpen));
  setView("chat");
  setFeedbackOpen(true);
  setQuestionsOpen(true);
  query = window.matchMedia(NARROW_QUERY);
  query.addEventListener("change", (event) => place(event.matches));
  place(query.matches);
}

// Opens the sheet with only `turnId`'s card (the others are hidden until it closes). Only on narrow screens, where the
// tags that call it can be seen.
export function openFeedbackSheet(turnId, opener) {
  if (!isNarrow() || !state.cards.has(turnId)) return;
  onSheetOpen();
  sheetTurn = turnId;
  for (const [id, turnCard] of state.cards) turnCard.hidden = id !== turnId;
  sheet.open(opener);
}

// Closes the sheet if it is open (the session leaves the screen: the page scrolls again and Tab is free).
export function closeFeedbackSheet() {
  sheet.close();
}

// A card that arrives while the sheet shows another turn stays out of it until the sheet closes.
export function placeNewCard(turnCard) {
  if (sheetTurn !== null) turnCard.hidden = true;
}

// The help panel shows while the class panel, the lesson's card or the story's help has something (from medium up it
// never shows: they are above the chat and in the column). `open` opens it or folds it.
export function showHelp(open) {
  const inClass = $("class-box").childNodes.length > 0;
  const lesson = $("lesson-box").childNodes.length > 0;
  const story = $("story-box").childNodes.length > 0;
  help.node.hidden = !inClass && !lesson && !story;
  if (inClass) help.setTitle(t("session.help_class"));
  else help.setTitle(lesson ? t("session.help_lesson") : t("session.help_story"));
  help.setOpen(open);
}

// The report, a result or "Practice your words" arrived: the session bar shows the switch and, on narrow screens, the
// summary view takes the screen.
export function showSummary() {
  $("view-switch").hidden = false;
  setView("summary");
  setFeedbackOpen(true);
}

// A new session: the sheet closed, the chat in view, without the switch, and the help panel as its boxes say (empty).
export function resetLayout() {
  closeFeedbackSheet();
  $("view-switch").hidden = true;
  setView("chat");
  setFeedbackOpen(true);
  setQuestionsOpen(true);
  showHelp(false);
}
