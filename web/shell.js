// The frame of the page: the header with the menu, the layout with the companion pane, the start screen (#setup) with
// one empty panel per screen, and the session screen (#practice). Each screen fills its own panel (mount<Screen>).
import { t } from "./i18n.js";
import { el } from "./ui.js";
import { button, iconButton } from "./components/button.js";
import { FOCUS_RING } from "./components/classes.js";
import { textArea } from "./components/field.js";
import { icon } from "./components/icons.js";
import { NOTE } from "./screens/frame.js";

// Every class is written out whole (Tailwind finds them by scanning this file). Two states of the body change the
// layout: `has-companion` while the companion is on screen (companion.js) and `data-session` while a session is
// (nav.js, setNavEnabled).

// The header. When wide, one row 64 px tall: the name, the menu, then the status and the profile button. Below that,
// the name, the status and the profile button on a first row (44 px) and the menu on a row of its own (52 px): 113 px
// with the padding, the gap and the border (the session's height counts on both). Narrow, it is hidden in a session.
const HEADER = "flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line px-4 py-1.5 lg:h-16 lg:flex-nowrap "
  + "lg:px-5 lg:py-0 in-data-session:max-md:hidden";
const TITLE = "m-0 min-w-0 flex-1 text-base leading-tight font-bold md:text-lg lg:flex-none lg:whitespace-nowrap";
// The menu never wraps. On its own row it slides sideways when the items do not fit (narrow; nav.js fades the edges
// that hide some), without a scrollbar. In the wide row it never shrinks below its items, which it centres: the status
// gives way instead (it wraps). The padding keeps the items' focus ring inside it; in a session it is dimmed.
const MENU = "order-last flex min-w-0 basis-full gap-1 overflow-x-auto p-1 scroll-px-6 [scrollbar-width:none] "
  + "[&::-webkit-scrollbar]:hidden lg:order-none lg:shrink-0 lg:grow lg:basis-auto lg:justify-center-safe "
  + "in-data-session:opacity-50";
// A menu item is a pill of its own, not one of the button component's variants (button.js); the current screen's
// item is filled.
const MENU_ITEM = "inline-flex min-h-11 shrink-0 items-center rounded-full border-0 bg-transparent px-4 py-2 text-base "
  + "font-medium whitespace-nowrap text-muted cursor-pointer transition-colors hover:bg-accent-soft "
  + "hover:text-accent-strong aria-[current=page]:bg-selected aria-[current=page]:font-semibold "
  + `aria-[current=page]:text-text ${FOCUS_RING}`;
// Below wide it keeps its width (the status on one line); in the wide row it may narrow, wrapping the status.
const SIDE = "flex shrink-0 items-center gap-2 lg:shrink";
const STATUS = "text-right text-sm leading-tight text-muted";

// The content: at most 1200 px wide and centred; with the companion on screen, the whole width.
const MAIN = "mx-auto max-w-[1200px] p-4 in-[.has-companion]:max-w-none";
// With the companion on screen: when wide, her column on the left and the content on the right; otherwise her strip
// on top and the content under it. Without her (the pane stays hidden) only the content shows.
const LAYOUT = "flex flex-col gap-3 in-[.has-companion]:lg:grid "
  + "in-[.has-companion]:lg:grid-cols-[minmax(280px,34%)_minmax(0,1fr)] in-[.has-companion]:lg:items-start "
  + "in-[.has-companion]:lg:gap-4";
// Her pane, hidden until she loads. When wide, a column as tall as the window below the header (64 px) and main's
// padding (2 rem), which stays in view while the page scrolls, with the standing box over the bottom of her picture;
// otherwise the standing box goes under the strip.
const PANE = "relative hidden flex flex-col gap-2 lg:sticky lg:top-4 lg:h-[calc(100dvh-6rem)]";
// Her picture (her colours behind it: #companion-canvas in app.css). When wide the whole column; otherwise the strip,
// 180 px tall on the menu's screens and 96 px during a session.
const CANVAS = "block h-45 w-full min-h-0 rounded-[14px] border border-line in-data-session:max-lg:h-24 lg:h-full";
// The standing box, on the card's tone at 85 % (her picture shows through it when wide): the greeting's bubble, with
// its tip towards her, then the status line and the days away; an empty bubble or days away line takes no room.
const STANDING = "hidden flex flex-col gap-1.5 rounded-[10px] border border-line bg-card/85 px-2.5 py-2 lg:absolute "
  + "lg:inset-x-2 lg:bottom-2";
const BUBBLE = "relative rounded-[10px] border border-line bg-card px-2.5 py-2 text-[0.95rem] empty:hidden "
  + "after:absolute after:-top-[7px] after:left-6 after:size-3 after:rotate-45 after:border-t after:border-l "
  + "after:border-line after:bg-card";
const STANDING_TEXT = "text-[0.85rem] text-text";
const AWAY = "text-[0.85rem] text-muted empty:hidden";

// The start screen: at most 640 px wide and centred, 1160 px on Stories (nav.js marks it `wide`), with one panel per
// screen (`tab-panel` is the hook nav.js shows and hides them by) and the warnings line under them.
const SETUP = "mx-auto flex max-w-[640px] flex-col gap-2.5 [&.wide]:max-w-[1160px]";
const TAB_PANEL = "tab-panel flex flex-col gap-2.5";
const WARNINGS = "min-h-[1em] text-bad";
// The session: the chat and, from medium up, the feedback column (420 px) beside it; on narrow screens the chat alone.
// It fills the window below the header and main's padding (2 rem): 64 px of header when wide (6 rem in all), 113 px in
// medium (145 px) and none when narrow (the header is hidden there during a session); in medium and narrow her strip
// (96 px) and the 12 px gap under it come off too (253 px and 140 px). Narrow, it is never shorter than 26 rem: in a
// very short window the page scrolls instead of squeezing the log.
const PRACTICE = "hidden grid grid-cols-1 gap-4 md:grid-cols-[minmax(0,1fr)_420px] "
  + "data-[feedback=collapsed]:md:grid-cols-[minmax(0,1fr)_auto] max-md:h-[calc(100dvh-2rem)] "
  + "max-md:min-h-[26rem] in-[.has-companion]:max-md:h-[calc(100dvh-140px)] md:max-lg:h-[calc(100dvh-145px)] "
  + "in-[.has-companion]:md:max-lg:h-[calc(100dvh-253px)] lg:h-[calc(100dvh-6rem)]";

// The session's chat column: the session bar on top, the middle (the log and, from medium up, a class's panel right
// above it), the retry hint and the talk bar and a class's ask row at the bottom; on narrow screens, the help panel
// under the session bar (layout.js puts them there) and the summary view.
const CHAT = "flex min-h-0 min-w-0 flex-col gap-2";
// The middle of the chat column. From medium up it takes what the bars leave, and when a class's panel (down to its
// least height) and the log's least height do not fit there, it is what scrolls: the session bar, the talk bar and the
// ask row always stay in view, nothing drawn over anything. On narrow screens it is only the log's frame: never under
// the log's least height, and it gives way to the summary view as the log does.
const MIDDLE = "flex min-h-24 flex-1 flex-col gap-2 max-md:in-data-[view=summary]:hidden md:min-h-0 md:overflow-y-auto "
  + `md:overscroll-contain ${FOCUS_RING}`;
// The class panel's box (class-panel.js fills it): empty, it takes no room. Above the chat (from medium up) it may
// shrink in a short window, its body scrolling, down to the least height class-panel.js keeps in `--class-min` (its
// controls and a readable body); without it, never below its content. In the help panel, a card itself, it keeps its
// height (the panel's body scrolls) and its card loses its padding (layout.js marks its place in `data-place`).
const CLASS_BOX = "flex min-w-0 flex-col empty:hidden md:min-h-(--class-min) data-[place=help]:*:p-0 "
  + "data-[collapsed=false]:in-data-[questions=collapsed]:md:flex-1 "
  + "data-[collapsed=false]:in-data-[questions=collapsed]:md:min-h-0 "
  + "data-[collapsed=false]:in-data-[questions=collapsed]:md:overflow-hidden";
// Collapsible header for the questions/chat area in class mode.
const QUESTIONS_BAR = "flex shrink-0 max-md:in-data-[view=summary]:hidden";
const QUESTIONS_TOGGLE = "group flex min-h-11 w-full min-w-0 items-center justify-between gap-2 rounded-[14px] "
  + "border-0 bg-card px-4 py-2 text-left text-sm font-semibold text-text cursor-pointer transition-colors "
  + `hover:bg-accent-soft ${FOCUS_RING}`;
const QUESTIONS_CHEVRON = "shrink-0 text-muted transition-transform duration-200 group-aria-expanded:rotate-180 "
  + "motion-reduce:transition-none";
// The session bar: on narrow screens a back arrow first (it does what End does); then the mode and what it is about,
// with the progress under them and, on narrow screens, the status (the header, which shows it otherwise, is hidden
// there during a session); End last. Once the report or a result is in, on narrow screens the switch between the
// summary and the chat takes a row of its own under them.
const SESSION_BAR = "flex min-h-14 flex-wrap items-center gap-2 rounded-[14px] bg-card px-2 py-1.5 md:px-4";
const SESSION_HEADING = "flex min-w-0 flex-1 flex-col";
const SESSION_TITLE = "m-0 min-w-0 truncate text-sm text-muted";
const SESSION_MODE = "font-semibold text-text";
const SESSION_TOPIC = "ml-1.5 before:mr-1.5 before:content-['·']";
const SESSION_META = "flex min-w-0 flex-wrap items-baseline gap-x-3 text-xs";
const PROGRESS = "m-0 shrink-0 font-semibold whitespace-nowrap text-accent-strong";
const SESSION_STATUS = "m-0 min-w-0 truncate text-muted md:hidden";
// "Summary · Chat" (narrow screens only): two toggle buttons, the one in view pressed.
const VIEW_SWITCH = "order-last flex basis-full gap-1 md:hidden";
const VIEW_OPTION = "flex-1 aria-pressed:bg-selected aria-pressed:text-text";
// The boxes that scroll (the summary view, the log and the feedback column) carry the focus ring too: the browser makes
// one a Tab stop when it scrolls and holds nothing Tab can reach, so the keyboard can scroll it.
// The summary view (narrow screens): the report or the result and "Practice your words", in the chat's place.
const SUMMARY_VIEW = "flex min-h-0 flex-1 flex-col overflow-y-auto overscroll-contain md:hidden "
  + FOCUS_RING;
// The log takes what the bars (and a class's panel) leave in the middle and scrolls. In a class, from medium up, it is
// at least as tall as its newest line (`--log-min`, chat.js's followChat), so that line always shows whole when the
// middle follows the chat. In the summary view (narrow screens) it gives way to it, as the talk bar does.
const LOG = "flex min-h-24 flex-1 flex-col gap-2 overflow-y-auto p-2 md:min-h-32 "
  + "md:in-data-[mode=class]:min-h-[var(--log-min,8rem)] in-data-[questions=collapsed]:hidden "
  + `max-md:in-data-[view=summary]:hidden ${FOCUS_RING}`;
// The talk bar: the microphone in the middle (session.js puts it there) with Retry and Replay audio at its sides, and
// on wide and medium screens, under them, how to talk. The top padding leaves room for the microphone's halo.
const TALK_BAR = "flex shrink-0 flex-col items-center gap-2 rounded-[14px] bg-card px-3 pt-4 pb-3 "
  + "in-data-[questions=collapsed]:hidden max-md:in-data-[view=summary]:hidden";
const TALK_ROW = "flex items-center justify-center gap-6";
const TALK_HINT = "m-0 text-center text-sm text-muted max-md:hidden";
// The feedback column, on the right from medium up (on narrow screens layout.js moves its boxes out and it is hidden):
// on the page's tone, its heading, then the story's help, the lesson's card, the report or result with "Practice your
// words", the immersion note and the turns' cards, each a card of its own; an empty box takes no room. It scrolls on
// its own (`feedback` is the hook showInPanel scrolls it by).
const FEEDBACK = "feedback flex min-h-0 min-w-0 flex-col gap-3 overflow-y-auto max-md:hidden "
  + "in-data-[feedback=collapsed]:w-11 in-data-[feedback=collapsed]:items-center "
  + `in-data-[feedback=collapsed]:overflow-hidden ${FOCUS_RING}`;
const FEEDBACK_HEAD = "flex shrink-0 items-center justify-between gap-2 in-data-[feedback=collapsed]:flex-col";
const FEEDBACK_TITLE = "m-0 px-1 text-sm font-semibold text-muted in-data-[feedback=collapsed]:hidden";
const FEEDBACK_RAIL = "block select-none text-xs font-semibold text-muted [writing-mode:vertical-rl] rotate-180";
const FEEDBACK_CHEVRON = "shrink-0 rotate-90 transition-transform duration-200 group-aria-expanded:-rotate-90 "
  + "motion-reduce:transition-none";
const FEEDBACK_BODY = "flex min-h-0 min-w-0 flex-1 flex-col gap-3 in-data-[feedback=collapsed]:hidden";
// In the help panel and in the sheet, which are cards themselves, the cards inside the boxes lose their padding: a card
// never goes inside another one (layout.js marks each box's place in `data-place`).
const HELP_BOX = "empty:hidden data-[place=help]:*:p-0";
const FEEDBACK_STACK = "flex min-w-0 flex-col gap-3 empty:hidden";
const TURN_CARDS = `${FEEDBACK_STACK} data-[place=sheet]:*:p-0`;

// The screens of the menu in order: the id of each one (its data-screen, which nav.js goes by) and its label. Profile
// is not in the menu: the profile button opens it. A new screen is added here and given its panel in setupScreen.
function menuList() {
  return [
    ["conversation", t("shell.tab_conversation")],
    ["interview", t("shell.tab_interview")],
    ["lessons", t("shell.tab_lessons")],
    ["stories", t("shell.tab_stories")],
    ["classes", t("shell.tab_classes")],
    ["pronunciation", t("shell.tab_pronunciation")],
  ];
}

// The first screen, Conversation, is the one shown.
function menuItem([screen, label], index) {
  const item = el("button", MENU_ITEM, label);
  item.type = "button";
  item.dataset.screen = screen;
  if (index === 0) item.setAttribute("aria-current", "page");
  return item;
}

function pageHeader() {
  const menu = el("nav", MENU);
  menu.id = "main-nav";
  menu.setAttribute("aria-label", t("shell.menu"));
  menu.append(...menuList().map(menuItem));
  const status = el("span", STATUS, t("shell.disconnected"));
  status.id = "status";
  const profile = iconButton({ icon: "user", label: t("shell.tab_profile"), variant: "ghost", id: "profile-btn" });
  profile.dataset.screen = "profile";
  profile.classList.add("aria-[current=page]:bg-selected", "aria-[current=page]:text-text",
    "in-data-session:opacity-50");
  const side = el("div", SIDE);
  side.append(status, profile);
  const node = el("header", HEADER);
  node.append(el("h1", TITLE, "Mentora AI"), menu, side);
  return node;
}

// Hidden until the companion loads (initCompanion); the standing box under her is only shown on the start screen.
function companionPane() {
  const canvas = el("canvas", CANVAS);
  canvas.id = "companion-canvas";
  canvas.setAttribute("role", "img"); // a picture: without a role, a canvas's name is not announced
  canvas.setAttribute("aria-label", t("shell.companion_label"));
  const bubble = el("div", BUBBLE);
  bubble.id = "companion-bubble";
  const standingText = el("div", STANDING_TEXT);
  standingText.id = "companion-status";
  const away = el("div", AWAY);
  away.id = "companion-away";
  const standing = el("div", STANDING);
  standing.id = "companion-standing";
  standing.append(bubble, standingText, away);
  const pane = el("aside", PANE);
  pane.id = "companion-pane";
  pane.append(canvas, standing);
  return pane;
}

// One empty panel per screen, in the order of the menu with Profile last; the first one is shown.
function setupScreen() {
  const conversation = el("div", TAB_PANEL);
  conversation.id = "tab-conversation";
  const interview = el("div", `${TAB_PANEL} hidden`);
  interview.id = "tab-interview";
  const lessons = el("div", `${TAB_PANEL} hidden`);
  lessons.id = "tab-lessons";
  const stories = el("div", `${TAB_PANEL} hidden`);
  stories.id = "tab-stories";
  const classes = el("div", `${TAB_PANEL} hidden`);
  classes.id = "tab-classes";
  const pronunciation = el("div", `${TAB_PANEL} hidden`);
  pronunciation.id = "tab-pronunciation";
  const profile = el("div", `${TAB_PANEL} hidden`);
  profile.id = "tab-profile";
  const warnings = el("p", WARNINGS);
  warnings.id = "warnings";
  const setup = el("section", SETUP);
  setup.id = "setup";
  setup.append(conversation, interview, lessons, stories, classes, pronunciation, profile, warnings);
  return setup;
}

// The session bar. Its title and the topic are filled in by session.js when a session starts.
function sessionBar() {
  const back = iconButton({ icon: "arrow-left", label: t("shell.end"), variant: "ghost", id: "session-back" });
  back.classList.add("md:hidden");
  const mode = el("span", SESSION_MODE);
  mode.id = "session-mode";
  const topic = el("span", `${SESSION_TOPIC} hidden`);
  topic.id = "session-topic";
  const title = el("p", SESSION_TITLE);
  title.append(mode, topic);
  const progress = el("p", `${PROGRESS} hidden`);
  progress.id = "progress";
  const status = el("p", SESSION_STATUS);
  status.id = "session-status";
  const meta = el("div", SESSION_META);
  meta.append(progress, status);
  const heading = el("div", SESSION_HEADING);
  heading.append(title, meta);
  const end = button({ label: t("shell.end"), size: "sm", id: "end-btn" });
  end.classList.add("shrink-0"); // the title gives way instead
  const bar = el("div", SESSION_BAR);
  bar.id = "session-bar";
  bar.append(back, heading, end, viewSwitch());
  return bar;
}

// "Summary · Chat", hidden until the report, a result or "Practice your words" arrives (layout.js wires it).
function viewSwitch() {
  const summary = button({ label: t("session.view_summary"), variant: "ghost", id: "view-summary" });
  const chat = button({ label: t("session.view_chat"), variant: "ghost", id: "view-chat" });
  for (const option of [summary, chat]) option.classList.add(...VIEW_OPTION.split(" "));
  const node = el("div", VIEW_SWITCH);
  node.id = "view-switch";
  node.setAttribute("role", "group");
  node.setAttribute("aria-label", t("session.view_label"));
  node.hidden = true;
  node.append(summary, chat);
  return node;
}

// The talk bar, without the microphone: initSession puts it between Retry and Replay audio.
function talkBar() {
  const retry = iconButton({ icon: "rotate-ccw", label: t("shell.retry"), id: "retry-btn" });
  retry.disabled = true;
  const replay = iconButton({ icon: "volume-2", label: t("shell.replay"), id: "replay-btn" });
  replay.disabled = true;
  const row = el("div", TALK_ROW);
  row.append(retry, replay);
  const hint = el("p", TALK_HINT, t("shell.talk_hint"));
  hint.id = "talk-hint";
  const bar = el("div", TALK_BAR);
  bar.append(row, hint);
  return bar;
}

// The typed doubts of a class, under the talk bar (session.js shows the row in a class only). The box takes the row,
// and "Ask" keeps its label on one line. The box holds at most what the server takes (ASK_MAX in
// app/classes/teaching.py): a longer paste is cut there, instead of being sent, refused and lost from the box.
const ASK_ROW = "flex shrink-0 items-end gap-2 in-data-[questions=collapsed]:hidden "
  + "max-md:in-data-[view=summary]:hidden";
const ASK_SEND = "shrink-0 whitespace-nowrap";
const ASK_MAX = 2000;

function askRow() {
  const input = textArea({ id: "ask-input", rows: 2, placeholder: t("session.ask_placeholder") });
  input.maxLength = ASK_MAX;
  input.setAttribute("aria-label", t("session.ask_label"));
  const send = button({ label: t("session.ask_send"), variant: "primary", id: "ask-send" });
  send.classList.add(...ASK_SEND.split(" "));
  send.disabled = true;
  const row = el("div", `${ASK_ROW} hidden`);
  row.id = "ask-row";
  row.append(input, send);
  return row;
}

// Collapsible bar for the questions/chat section in class mode.
function questionsBar() {
  const toggle = el("button", QUESTIONS_TOGGLE);
  toggle.type = "button";
  toggle.id = "questions-toggle";
  toggle.setAttribute("aria-expanded", "true");
  toggle.setAttribute("aria-controls", "log");
  const chevron = icon("chevron-down");
  chevron.setAttribute("class", QUESTIONS_CHEVRON);
  toggle.append(el("span", "", t("session.questions_title")), chevron);
  const bar = el("div", `${QUESTIONS_BAR} hidden`);
  bar.id = "questions-bar";
  bar.append(toggle);
  return bar;
}

// The chat with its bars on the left and the feedback column on the right.
function practiceScreen() {
  const summaryView = el("div", SUMMARY_VIEW);
  summaryView.id = "summary-view";
  summaryView.hidden = true;
  const chatLog = el("div", LOG);
  chatLog.id = "log";
  const retryHint = el("p", NOTE);
  retryHint.classList.add("hidden", "in-data-[questions=collapsed]:hidden");
  retryHint.id = "retry-hint";
  const classBox = el("div", CLASS_BOX);
  classBox.id = "class-box";
  const middle = el("div", MIDDLE);
  middle.id = "chat-middle";
  middle.append(classBox, questionsBar(), chatLog);
  const chat = el("div", CHAT);
  chat.append(sessionBar(), summaryView, middle, retryHint, talkBar(), askRow());

  const storyBox = el("div", HELP_BOX);
  storyBox.id = "story-box";
  const lessonBox = el("div", HELP_BOX);
  lessonBox.id = "lesson-box";
  const reportBox = el("div", FEEDBACK_STACK);
  reportBox.id = "report-box";
  const immersionNote = el("p", `${NOTE} px-1 hidden`, t("shell.immersion_note"));
  immersionNote.id = "immersion-note";
  const feedbackList = el("div", TURN_CARDS);
  feedbackList.id = "feedback-list";
  const toggle = iconButton({ icon: "chevron-down", label: t("session.feedback_hide"), variant: "ghost",
    id: "feedback-collapse" });
  toggle.classList.add("group");
  toggle.setAttribute("aria-expanded", "true");
  toggle.setAttribute("aria-controls", "feedback-body");
  toggle.childNodes[0].setAttribute("class", FEEDBACK_CHEVRON);
  const rail = el("span", FEEDBACK_RAIL, t("shell.feedback"));
  rail.id = "feedback-rail";
  rail.hidden = true;
  rail.setAttribute("aria-hidden", "true");
  const head = el("div", FEEDBACK_HEAD);
  head.append(el("h2", FEEDBACK_TITLE, t("shell.feedback")), toggle, rail);
  const body = el("div", FEEDBACK_BODY);
  body.id = "feedback-body";
  body.append(storyBox, lessonBox, reportBox, immersionNote, feedbackList);
  const column = el("aside", FEEDBACK);
  column.id = "feedback-column";
  column.append(head, body);

  const practice = el("section", PRACTICE);
  practice.id = "practice";
  practice.append(chat, column);
  return practice;
}

export function mountShell(root) {
  const content = el("div");
  content.append(setupScreen(), practiceScreen());
  const layout = el("div", LAYOUT);
  layout.append(companionPane(), content);
  const main = el("main", MAIN);
  main.append(layout);
  root.append(pageHeader(), main);
}
