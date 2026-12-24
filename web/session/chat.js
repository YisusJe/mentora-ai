// The chat of the session: the status line, the log of messages and the transcript of each turn with its marks.
import { t } from "../i18n.js";
import { $, el, notInitialized } from "../ui.js";
import { card } from "../components/card.js";
import { companionIdle } from "../companion/companion.js";
import { NOTE } from "../screens/frame.js";
import { state } from "./state.js";
import { summaryTag } from "./feedback-summary.js";
import { openFeedbackSheet, placeNewCard } from "./layout.js";
import { scrollToShow } from "./class-view.js";

// Set by initChat: feedback.js owns the first three and imports this module, so they are passed in instead of
// imported; `setTalkDisabled` is the microphone's, which session.js builds.
let closeCorrections = notInitialized("initChat");
let showInPanel = notInitialized("initChat");
let issueTitle = notInitialized("initChat");
let setTalkDisabled = notInitialized("initChat");

export function initChat(callbacks) {
  ({ closeCorrections, showInPanel, issueTitle, setTalkDisabled } = callbacks);
}

// The status shows in the header and, on narrow screens, where the header is hidden during a session, in the session
// bar.
export function setStatus(text) {
  $("status").textContent = text;
  $("session-status").textContent = text;
}

export function finishedLabel() {
  if (state.mode === "class") return t("session.finished_class");
  if (state.mode === "story") return t("session.finished_story");
  if (state.mode === "lesson") return t("session.finished_lesson");
  return state.mode === "conversation" ? t("session.finished_conversation") : t("session.finished_interview");
}

export function endingLabel() {
  if (state.mode === "class") return t("session.ending_class");
  if (state.mode === "story") return t("session.ending_story");
  if (state.mode === "lesson") return t("session.ending_lesson");
  return state.mode === "conversation" ? t("session.ending_conversation") : t("session.ending_interview");
}

// The look of each kind of message in the log (every class written out whole: Tailwind finds them by scanning this
// file). The companion's bubbles on the card's tone and the learner's on the accent, each with its corner towards who
// speaks straight; the lines of the system centred, muted or, for errors, red. On the accent, the wavy underline of a
// pronunciation problem takes the text's colour (its red would barely show). The companion's bubble (its shape and her
// tone) is exported: her reaction to a practice attempt (practice-words.js) is one of her bubbles too.
const BUBBLE_SHAPE = "rounded-[14px] px-3.5 py-2.5";
export const COMPANION_BUBBLE = `${BUBBLE_SHAPE} rounded-tl-sm border border-line bg-card text-text`;
const BUBBLE = "max-w-[82%] leading-snug wrap-anywhere";
const SYSTEM_LINE = "max-w-full self-center px-2 text-center text-sm wrap-anywhere";
const MESSAGES = {
  partner: `${BUBBLE} self-start ${COMPANION_BUBBLE}`,
  you: `${BUBBLE} ${BUBBLE_SHAPE} self-end rounded-tr-sm bg-accent text-on-accent [&_.pron-issue]:decoration-current`,
  system: `${SYSTEM_LINE} text-muted`,
  "system error": `${SYSTEM_LINE} text-bad`,
};

// `kind`: "partner" (the companion), "you", "system" or "system error". `follow`: whether a class's middle follows this
// line (followChat); her opening greeting does not, so the class opens at the panel's title.
export function addMessage(kind, content, { follow = true } = {}) {
  if (!Object.hasOwn(MESSAGES, kind)) throw new Error(`Unknown message kind "${kind}"`);
  const node = el("div", MESSAGES[kind]);
  if (typeof content === "string") node.textContent = content;
  else node.append(...content); // nodes already built with textContent / createTextNode
  $("log").appendChild(node);
  $("log").scrollTop = $("log").scrollHeight;
  if (follow) followChat(node);
  return node;
}

// The least height of the log from medium up (md:min-h-32 in shell.js).
const LOG_MIN_PX = 128;

// In a class the middle of the chat column (the class panel and the log, shell.js's MIDDLE) follows the chat: the log
// grows, from medium up, to hold the newest line whole (`--log-min`, which shell.js's LOG uses in a class), and the
// middle scrolls until that line is whole in view (its top, if it is taller than the middle). It never scrolls the
// page: only the middle, which on narrow screens does not scroll at all (the log scrolls on its own, as in every other
// session). Outside the class nothing changes.
export function followChat(node) {
  if (state.mode !== "class" || !node || $("practice").dataset.questions === "collapsed") return;
  const log = $("log");
  const style = window.getComputedStyle(log);
  const padding = (Number.parseFloat(style.paddingTop) || 0) + (Number.parseFloat(style.paddingBottom) || 0);
  const needed = Math.ceil(node.getBoundingClientRect().height + padding);
  log.style.setProperty("--log-min", `${Math.max(needed, LOG_MIN_PX)}px`);
  log.scrollTop = log.scrollHeight;
  const middle = $("chat-middle");
  middle.scrollTop += scrollToShow(middle.getBoundingClientRect(), node.getBoundingClientRect());
}

// The typed doubt can be sent when the text is not empty, nobody is answering, the class goes on and no correction is
// pending (the server refuses a doubt until the Coach has redone the corrected turn).
export function refreshAsk() {
  const empty = $("ask-input").value.trim() === "";
  $("ask-send").disabled = empty || state.busy || state.finished || state.correcting !== null || !state.ws;
}

export function setBusy(busy) {
  state.busy = busy;
  setTalkDisabled(busy || state.finished);
  refreshAsk();
  for (const button of $("feedback-list").querySelectorAll(".correct-btn")) button.disabled = busy;
  if (state.finished) setStatus(finishedLabel());
  else setStatus(busy ? t("session.thinking") : t("session.your_turn"));
}

// The marks of a transcript, in the learner's bubble and in the quote of its card: a doubtful word dotted, a measured
// pronunciation problem wavy and red (in the learner's bubble, the text's colour: MESSAGES.you finds it by its
// `pron-issue` hook). The quote of a turn's card is muted italic, with "(corrected)" after it once it was corrected.
const DOUBTFUL = "cursor-help underline decoration-dotted underline-offset-3";
const PRON_ISSUE = "pron-issue cursor-help underline decoration-wavy decoration-bad underline-offset-3";
const QUOTE = `quote italic ${NOTE}`;
const CORRECTED = "text-xs not-italic";

// Marks of the transcript: `doubtful` (Set of word indices, dotted) and `pron` (Map index → title, wavy). When the
// turn arrives there are only Whisper's doubtful words.
export function initialMarks(ev) {
  return { doubtful: new Set(Array.isArray(ev.doubtful) ? ev.doubtful : []), pron: new Map() };
}

function hasMarks(ev, marks) {
  return Array.isArray(ev.words) && (marks.doubtful.size > 0 || marks.pron.size > 0);
}

// The line under the quote that explains the dotted and wavy words.
function marksLegend() {
  return el("p", `legend ${NOTE}`, t("session.marks_legend"));
}

// Nodes of the transcript: doubtful words are dotted and measured pronunciation problems wavy (they win over the
// doubt); without marks, a single text node.
function transcriptNodes(ev, marks = initialMarks(ev)) {
  if (!hasMarks(ev, marks)) return [document.createTextNode(ev.text)];
  const nodes = [];
  ev.words.forEach((w, i) => {
    if (i > 0) nodes.push(document.createTextNode(" "));
    if (marks.pron.has(i)) {
      const span = el("span", PRON_ISSUE, w.text);
      span.title = marks.pron.get(i);
      nodes.push(span);
    } else if (marks.doubtful.has(i)) {
      const span = el("span", DOUBTFUL, w.text);
      span.title = t("session.doubtful_title");
      nodes.push(span);
    } else {
      nodes.push(document.createTextNode(w.text));
    }
  });
  return nodes;
}

export function youContent(ev, marks) {
  const nodes = transcriptNodes(ev, marks);
  if (ev.retry) nodes.push(document.createTextNode(`  ${t("session.attempt", { attempt: ev.attempt })}`));
  return nodes;
}

export function quoteContent(ev, marks) {
  const nodes = [document.createTextNode('"'), ...transcriptNodes(ev, marks), document.createTextNode('"')];
  if (ev.corrected) nodes.push(el("span", CORRECTED, ` ${t("session.corrected")}`));
  return nodes;
}

// The quote that heads a turn's card (`quote` is its hook: markTurn paints it again with what was measured).
export function feedbackQuote(ev, marks) {
  const quote = el("p", QUOTE);
  quote.append(...quoteContent(ev, marks));
  return quote;
}

// The line a card shows while its feedback is on its way (`analyzing` is the hook renderFeedback removes it by).
export function analyzingNote(text) {
  return el("p", `analyzing ${NOTE}`, text);
}

export function onTranscript(ev) {
  const marks = initialMarks(ev);
  state.lastTurnId = ev.turn_id;
  state.lastTurnPrompt = state.retryPrompt;
  state.whisperWords.set(ev.turn_id, Array.isArray(ev.words) ? ev.words : []);
  closeCorrections(); // the previous turn is fixed now: it can no longer be corrected
  state.transcripts.set(ev.turn_id, ev);
  state.youNodes.set(ev.turn_id, addMessage("you", youContent(ev, marks)));
  // Under the bubble, the tag that sums up the turn's card and opens it (narrow screens); in immersion, hidden too.
  const turnTag = summaryTag({ hidden: state.immersion, onOpen: (opener) => openFeedbackSheet(ev.turn_id, opener) });
  $("log").appendChild(turnTag.node);
  $("log").scrollTop = $("log").scrollHeight;
  state.summaryTags.set(ev.turn_id, turnTag);
  // The turn's feedback card: its quote and, until the feedback arrives, that it is being analyzed.
  const turnCard = card();
  if (state.immersion) turnCard.classList.add("hidden"); // immersion: it is created but not shown until the report
  turnCard.appendChild(feedbackQuote(ev, marks));
  if (hasMarks(ev, marks)) turnCard.appendChild(marksLegend());
  turnCard.appendChild(analyzingNote(t("session.analyzing")));
  $("feedback-list").prepend(turnCard);
  placeNewCard(turnCard);
  if (!state.immersion) showInPanel(turnCard);
  state.cards.set(ev.turn_id, turnCard);
  $("retry-btn").disabled = state.finished;
  state.retryNext = false;
  $("retry-hint").classList.add("hidden");
  if (ev.retry) {
    setBusy(false); // on a retry the partner does not answer
    companionIdle(state.mode); // nor does the companion: she stops thinking
  }
}

// Marks once the pronunciation is measured: the doubtful words the phonemes confirmed stop being doubtful and each
// problem gets a wavy underline.
function pronunciationMarks(ev, pron) {
  const marks = initialMarks(ev);
  for (const i of pron.confirmed) marks.doubtful.delete(i);
  for (const issue of pron.issues) for (const i of issue.indices) marks.pron.set(i, issueTitle(issue));
  return marks;
}

export function paintYou(turnId) {
  const ev = state.transcripts.get(turnId);
  const marks = state.marks.get(turnId);
  if (ev && marks) state.youNodes.get(turnId)?.replaceChildren(...youContent(ev, marks));
}

// Paints the turn again with what was measured: the quote and its legend now, and the "you" message once the card is
// in view (in immersion, at the end with the rest of the feedback: revealFeedback).
export function markTurn(turnId, turnCard, pron) {
  const ev = state.transcripts.get(turnId);
  if (!ev) return;
  const marks = pronunciationMarks(ev, pron);
  state.marks.set(turnId, marks);
  turnCard.querySelector(".quote").replaceChildren(...quoteContent(ev, marks));
  const legend = turnCard.querySelector(".legend");
  if (!hasMarks(ev, marks)) legend?.remove();
  else if (!legend) turnCard.querySelector(".quote").after(marksLegend());
  if (!turnCard.classList.contains("hidden")) paintYou(turnId);
}

export function showProgress(answered, total) {
  const label = $("progress");
  label.textContent = t("session.progress", { current: Math.min(answered + 1, total), total });
  label.classList.remove("hidden");
}
