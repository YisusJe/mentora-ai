// The feedback card of each turn and, on the last turn, correcting what the transcriber heard.
import { t } from "../i18n.js";
import { $, el } from "../ui.js";
import { button } from "../components/button.js";
import { tag } from "../components/tag.js";
import { companionIdle, companionThinking } from "../companion/companion.js";
import { FAILURE, INSET, INSET_SHAPE, LABEL, NOTE, SECTION, STRONG, TEXT } from "../screens/frame.js";
import { changeRow, correctionEditor } from "./correction.js";
import { state } from "./state.js";
import { playWithStatus, sayUrl, turnClipUrl } from "./audio.js";
import { analyzingNote, feedbackQuote, initialMarks, markTurn, paintYou, refreshAsk, setBusy, youContent } from "./chat.js";
import { feedbackSummary } from "./feedback-summary.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the shared ones are in frame.js). A
// turn's card (built by chat.js) has its quote on top, then its parts under small headings (Correction, Pronunciation,
// More natural), the scores and the fluency in small muted lines and "Correct what I said". In a phrase, what the
// learner said is red and its correct form green; a warning goes on a soft red inset; a sound of the catalogue is a
// red tag with its explanation; a changed word's verdict, a tag with its tone over what the phonemes heard.
const YOURS = "m-0 text-sm text-bad";
const OK_LINE = "m-0 text-sm font-semibold text-ok-strong";
const WARNING = `${INSET_SHAPE} bg-bad-soft`;
const WARNING_LINE = "m-0 text-sm font-semibold text-bad";
const CATEGORY = "m-0 flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1";
const CATEGORY_TEXT = "min-w-0 text-sm text-muted";
const VERDICT = "flex min-w-0 flex-col items-start gap-1 pt-1";
const FOOTER = "flex min-w-0 flex-col gap-0.5";
const META = "m-0 text-xs text-muted wrap-anywhere";
const RAW = "m-0 max-w-full whitespace-pre-wrap wrap-anywhere rounded-[10px] bg-bg p-3 text-xs";

// --- "Correct what I said": only the last turn, with its feedback in view (never in immersion nor once finished) ---

// Removes the correct button and the editor, if one is open, from every card.
export function closeCorrections() {
  for (const node of $("feedback-list").querySelectorAll(".correct-btn, .correction-editor")) node.remove();
}

function canCorrect(turnId) {
  return turnId === state.lastTurnId && !state.finished && !state.immersion;
}

// `correct-btn` is its hook (closeCorrections and setBusy find it by it).
function correctButton(turnId) {
  const correct = button({ label: t("feedback.correct"), size: "sm", onClick: () => openCorrection(turnId, correct) });
  correct.classList.add("correct-btn", "self-start");
  correct.disabled = state.busy; // e.g. the feedback arrived before the companion's reply: wait until she answers
  return correct;
}

// Opens the editor under the quote (and its legend) and hides the button while it is open. The changes are always
// computed against Whisper's words, even if the starting text is that of an earlier correction.
function openCorrection(turnId, correct) {
  const turnCard = state.cards.get(turnId);
  const transcript = state.transcripts.get(turnId);
  if (!turnCard || !transcript || turnCard.querySelector(".correction-editor")) return;
  correct.classList.add("hidden");
  const editor = correctionEditor({
    words: state.whisperWords.get(turnId) ?? [],
    text: transcript.text,
    retry: Boolean(transcript.retry),
    onSubmit: (text) => submitCorrection(turnId, text, editor),
    onCancel: () => {
      editor.remove();
      correct.classList.remove("hidden");
    },
    playClip: (start, end, status) => playWithStatus(turnClipUrl(turnId, start, end), status),
    playSay: (text, status) => playWithStatus(sayUrl(text), status),
  });
  (turnCard.querySelector(".legend") ?? turnCard.querySelector(".quote")).after(editor);
  editor.querySelector("textarea").focus();
}

function submitCorrection(turnId, text, editor) {
  if (!state.ws || state.busy || state.finished) return; // a new turn is on its way: the editor closes with it
  state.ws.send(JSON.stringify({ type: "correct", turn_id: turnId, text }));
  state.lastAudio?.pause(); // her old reply stops playing
  setBusy(true);
  $("retry-btn").disabled = true;
  if (!state.transcripts.get(turnId)?.retry) companionThinking(); // the companion does not answer a retry
  editor.replaceChildren(el("p", NOTE, t("feedback.correction_sending")));
  state.correcting = { turnId, accepted: false };
  refreshAsk();
}

// The server accepted the correction: the turn now has the corrected text (no doubtful words: the learner checked it
// all) and the card waits for the new feedback. The measured marks are dropped: those of the misheard text no longer
// apply.
export function onTranscriptCorrected(ev) {
  const previous = state.transcripts.get(ev.turn_id);
  const turnCard = state.cards.get(ev.turn_id);
  if (!previous || !turnCard) return;
  const transcript = { ...previous, text: ev.text, words: ev.words, retry: ev.retry, attempt: ev.attempt,
    doubtful: [], corrected: true };
  state.transcripts.set(ev.turn_id, transcript);
  state.marks.delete(ev.turn_id);
  const marks = initialMarks(transcript);
  state.youNodes.get(ev.turn_id)?.replaceChildren(...youContent(transcript, marks));
  turnCard.replaceChildren(feedbackQuote(transcript, marks), analyzingNote(t("feedback.correction_analyzing")));
  state.summaryTags.get(ev.turn_id)?.set(null); // its tag says it is being analyzed again
  if (state.correcting?.turnId === ev.turn_id) state.correcting.accepted = true;
  if (ev.retry) {
    setBusy(false); // the companion does not answer a retry: only the feedback is redone
    companionIdle(state.mode);
  }
}

// The correction was not accepted (an `error` arrives and nothing else): the button comes back if the turn is still
// the last one.
export function rejectCorrection() {
  const { turnId } = state.correcting;
  state.correcting = null;
  const turnCard = state.cards.get(turnId);
  turnCard?.querySelector(".correction-editor")?.remove();
  const correct = turnCard?.querySelector(".correct-btn");
  if (correct && canCorrect(turnId)) correct.classList.remove("hidden");
  else correct?.remove();
  refreshRetryButton();
}

// What the phonemes say of a changed word: "whisper" (they heard the corrected word), "pron" (a pronunciation error),
// "notPron" (a difference no sound of the catalogue explains) or "unchecked" (not checked, or no sound was heard).
function verdictKind(word) {
  if (word.verdict === "whisper_error") return "whisper";
  if (word.verdict === "pronunciation_error") return "pron";
  if (word.verdict === "not_pronunciation" && word.produced_ipa) return "notPron";
  return "unchecked";
}

// The tag of a verdict: good news for the learner in green, a pronunciation error in red, the rest neutral.
function verdictTag(kind) {
  if (kind === "whisper") return tag(t("feedback.verdict_label_whisper"), "ok");
  if (kind === "pron") return tag(t("feedback.verdict_label_pron"), "bad");
  if (kind === "notPron") return tag(t("feedback.verdict_label_not_pron"), "neutral");
  return tag(t("feedback.verdict_label_unchecked"), "neutral");
}

// The text of a changed word's verdict.
function verdictText(word, kind) {
  const names = categoryNames(word.categories);
  const params = { word: word.word, produced: word.produced_ipa, expected: word.expected_ipa, sounds: names };
  if (kind === "whisper") return t("feedback.verdict_whisper", params);
  if (kind === "pron") return names ? t("feedback.verdict_pron_sounds", params) : t("feedback.verdict_pron", params);
  if (kind === "notPron") return t("feedback.verdict_not_pron", params);
  return t("feedback.verdict_unchecked", params);
}

// The verdict of a changed word: what the phonemes heard and, if it is a pronunciation error, its sounds with their
// explanation and the Coach's tip (the `tip` of that word's problem).
function verdictLine(word, pron) {
  const kind = verdictKind(word);
  const box = el("div", VERDICT);
  box.append(verdictTag(kind), el("p", TEXT, verdictText(word, kind)));
  if (kind === "pron") {
    box.append(...word.categories.map(categoryLine));
    const tip = pron?.issues.find((issue) => issue.indices.includes(word.index))?.tip;
    if (tip) box.appendChild(el("p", NOTE, tip));
  }
  return box;
}

// The changes of a correction, under the quote: "heard → corrected" with "▶ Your voice" and "▶ How to say it", and the
// verdict of each new word. Returns the indices of those words, so their pronunciation problems are not repeated.
function renderChanges(turnCard, ev) {
  const shown = new Set();
  const box = el("div", SECTION);
  const status = el("p", "error hidden");
  for (const change of ev.changes) {
    const buttons = [];
    if (change.start !== null && change.end !== null) {
      buttons.push(button({ label: t("session.play_your_voice"), size: "sm",
        onClick: () => playWithStatus(turnClipUrl(ev.turn_id, change.start, change.end), status) }));
    }
    if (change.meant && change.meant.length <= 200) {
      buttons.push(button({ label: t("session.play_how_said"), size: "sm",
        onClick: () => playWithStatus(sayUrl(change.meant), status) }));
    }
    const item = el("div", INSET);
    item.appendChild(changeRow(change, ...buttons));
    for (const word of change.words) {
      shown.add(word.index);
      item.appendChild(verdictLine(word, ev.pronunciation));
    }
    box.appendChild(item);
  }
  box.appendChild(status);
  (turnCard.querySelector(".legend") ?? turnCard.querySelector(".quote")).after(box);
  return shown;
}

export function onRepeatRequest() {
  // Asking for the question to be repeated does not count: the retry goes back to the last answer that counts (as the
  // server does).
  state.retryPrompt = state.previousRetryPrompt;
  refreshRetryButton();
}

// When the last turn is corrected, the companion's new reply stopped asking to repeat: the turn counts again and is
// the retryable one (undoes onRepeatRequest). The turn is checked rather than `state.correcting`, because the
// correction's feedback may arrive before the companion, who reopens her process.
export function onRepeatUndone() {
  state.retryPrompt = state.lastTurnPrompt;
  refreshRetryButton();
}

// Retry: disabled once finished, without a question to retry or while a correction is being processed.
function refreshRetryButton() {
  $("retry-btn").disabled = state.finished || state.correcting !== null || !state.retryPrompt;
  refreshAsk();
}

export function categoryNames(categories) {
  return categories.map((c) => c.name).join(", ");
}

// A sound of the catalogue: its name as a red tag and its explanation (a changed word's verdict, "Practice your words").
export function categoryLine(category) {
  const line = el("p", CATEGORY);
  line.append(tag(category.name, "bad"), el("span", CATEGORY_TEXT, category.explanation));
  return line;
}

export function issueTitle(issue) {
  const names = categoryNames(issue.categories) || t("feedback.measured");
  return issue.meant ? t("feedback.issue_meant_title", { sounds: names, meant: issue.meant }) : names;
}

function issueLine(issue) {
  const names = categoryNames(issue.categories);
  const params = { word: issue.word, meant: issue.meant, produced: issue.produced_ipa, expected: issue.expected_ipa,
    sounds: names };
  if (issue.meant) return names ? t("feedback.issue_meant_sounds", params) : t("feedback.issue_meant", params);
  return names ? t("feedback.issue_sounds", params) : t("feedback.issue", params);
}

// A part of the card under its small heading.
function part(title, ...nodes) {
  const node = el("div", SECTION);
  node.append(el("h3", LABEL, title), ...nodes);
  return node;
}

// A phrase of the learner on an inset, with what improves it, each line only if it comes and in this order: what they
// said (✗), its correct form (✓), the natural one and why. Also the native phrases of the report (results.js).
export function phraseBox({ yours, correct, natural, why }) {
  const box = el("div", INSET);
  if (yours !== undefined) box.appendChild(el("p", YOURS, `✗ ${yours}`));
  if (correct !== undefined) box.appendChild(el("p", OK_LINE, `✓ ${correct}`));
  if (natural !== undefined) box.appendChild(el("p", STRONG, `🗣 ${natural}`));
  if (why !== undefined) box.appendChild(el("p", NOTE, why));
  return box;
}

// "Correction": each correction of the Coach, or that there were no important mistakes.
function correctionsPart(corrections) {
  const nodes = corrections.map((c) => phraseBox({ yours: c.yours, correct: c.correct, natural: c.natural,
    why: c.why }));
  if (corrections.length === 0) nodes.push(el("p", OK_LINE, t("feedback.no_errors")));
  return part(t("feedback.heading_correction"), ...nodes);
}

// "Pronunciation": one inset per measured problem (and the Coach's tip, if he gave one). Those of the words in `skip`
// already came with their change's verdict; without any other, there is no part.
function pronunciationPart(pron, skip) {
  const issues = pron.issues.filter((issue) => !issue.indices.some((i) => skip.has(i)));
  if (issues.length === 0) return null;
  return part(t("feedback.heading_pronunciation"), ...issues.map((issue) => {
    const box = el("div", INSET);
    box.appendChild(el("p", TEXT, issueLine(issue)));
    if (issue.tip) box.appendChild(el("p", NOTE, issue.tip));
    return box;
  }));
}

// "More natural": how a native speaker would say it and the words the learner keeps repeating, if there are.
function naturalPart(fb) {
  const nodes = [];
  if (fb.native_version) nodes.push(el("p", TEXT, fb.native_version));
  for (const v of fb.variety) {
    nodes.push(el("p", TEXT, t("feedback.variety", { overused: v.overused, alternatives: v.alternatives.join(", ") })));
  }
  return nodes.length > 0 ? part(t("feedback.heading_natural"), ...nodes) : null;
}

export function renderFeedback(ev) {
  const turnCard = state.cards.get(ev.turn_id);
  if (!turnCard) return;
  turnCard.querySelector(".analyzing")?.remove();
  state.summaryTags.get(ev.turn_id)?.set(feedbackSummary(ev));
  let changed = new Set();
  if (ev.corrected) {
    turnCard.replaceChildren(turnCard.querySelector(".quote")); // the feedback of the misheard text does not stay
    changed = renderChanges(turnCard, ev);
  }
  if (ev.pronunciation) markTurn(ev.turn_id, turnCard, ev.pronunciation);
  if (ev.error) turnCard.appendChild(el("p", FAILURE, ev.error));
  const fb = ev.feedback;
  if (fb) turnCard.appendChild(correctionsPart(fb.corrections));
  const pron = ev.pronunciation ? pronunciationPart(ev.pronunciation, changed) : null;
  if (pron) turnCard.appendChild(pron);
  if (fb) {
    const natural = naturalPart(fb);
    if (natural) turnCard.appendChild(natural);
    if (fb.content) turnCard.appendChild(el("p", TEXT, fb.content));
    turnCard.append(...warningLines(fb.warnings));
  } else if (ev.raw) {
    turnCard.appendChild(el("pre", RAW, ev.raw));
  }
  const footer = el("div", FOOTER);
  if (fb) {
    const s = fb.scores;
    footer.appendChild(el("p", META,
      t("feedback.scores", { grammar: s.grammar, naturalness: s.naturalness, clarity: s.clarity })));
  }
  footer.appendChild(el("p", META, fluencyLine(ev.fluency)));
  turnCard.appendChild(footer);
  if (canCorrect(ev.turn_id)) turnCard.appendChild(correctButton(ev.turn_id));
  if (state.correcting?.turnId === ev.turn_id) {
    state.correcting = null; // the correction is over
    refreshRetryButton();
  }
}

function fluencyLine(f) {
  const fillers = Object.entries(f.fillers).map(([word, n]) => `${word}×${n}`).join(", ") || t("feedback.no_fillers");
  return t("feedback.fluency", { wpm: Math.round(f.wpm), count: f.long_pauses.length, fillers });
}

// Brings `node` to the top of the feedback panel if it ended up out of view or in its lower half, without moving the
// page. New content comes in above what was being read (in a lesson, under its card) and the browser keeps the earlier
// content in view: without this, the feedback of the second question onwards stayed hidden further up. On narrow
// screens the boxes are out of the panel (layout.js), in the sheet or the summary view: nothing to scroll there.
export function showInPanel(node) {
  const panel = node.closest(".feedback");
  if (!panel) return;
  const top = node.getBoundingClientRect().top - panel.getBoundingClientRect().top;
  if (top < 0 || top > panel.clientHeight / 2) panel.scrollTop += top;
}

export function revealFeedback() {
  for (const turnCard of state.cards.values()) turnCard.classList.remove("hidden");
  for (const turnTag of state.summaryTags.values()) turnTag.node.classList.remove("hidden"); // and their tags
  for (const turnId of state.marks.keys()) paintYou(turnId); // in immersion, the measured marks also arrive at the end
  $("immersion-note").classList.add("hidden");
}

// The label of a story warning; an unknown kind shows as it came.
function warningLabel(kind) {
  if (kind === "blame") return t("feedback.warning_blame");
  if (kind === "private_name") return t("feedback.warning_private_name");
  if (kind === "ai_overclaim") return t("feedback.warning_ai_overclaim");
  return kind;
}

// One inset per warning: a line with it (⚠ label: "quote") and, if there is one, another with the suggestion. Without
// warnings (or if they are missing), nothing.
export function warningLines(warnings) {
  if (!Array.isArray(warnings)) return [];
  return warnings.map((w) => {
    const box = el("div", WARNING);
    box.appendChild(el("p", WARNING_LINE, t("feedback.warning", { label: warningLabel(w.kind), quote: w.quote })));
    if (w.suggestion) box.appendChild(el("p", TEXT, `→ ${w.suggestion}`));
    return box;
  });
}
