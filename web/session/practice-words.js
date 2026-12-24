// The words to practise after a session, and the panel that practises one word with a sentence.
import { t } from "../i18n.js";
import { $, el, showStatus, postJson } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { levelBar } from "../components/level-bar.js";
import { tag } from "../components/tag.js";
import { companionReply } from "../companion/companion.js";
import { buttonRow, HEADING, NOTE } from "../screens/frame.js";
import { state } from "./state.js";
import { playWav, playWithStatus, sayLine, stopPracticeAudio } from "./audio.js";
import { COMPANION_BUBBLE } from "./chat.js";
import { categoryLine } from "./feedback.js";
import { blobToBase64, recordOnce } from "./recorder.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the shared ones are in frame.js). The
// words go one under the other, a line between them, each with its spelling large; the practice panel goes on an inset
// of the page's tone (in its card here and in the Pronunciation screen's training card), with the sentence large and the
// attempt's verdict as a tag; the companion's reaction is one of her bubbles of the chat (chat.js), a little smaller.
const LIST = "flex min-w-0 flex-col gap-4";
const WORD_ITEM = "flex min-w-0 flex-col gap-2 border-t border-line pt-4 first:border-t-0 first:pt-0";
const SPELLING = "m-0 min-w-0 text-xl font-bold wrap-anywhere";
const PANEL_BOX = "empty:hidden";
const PANEL = "flex min-w-0 flex-col gap-3 rounded-[10px] bg-bg p-3 wrap-anywhere";
const SENTENCE = "m-0 text-lg font-semibold leading-relaxed";
const RESULT = "flex min-w-0 flex-col items-start gap-2 empty:hidden";
const COMPANION_SAYS = `m-0 max-w-[90%] text-sm ${COMPANION_BUBBLE}`;
// The record button: primary at rest; while it records, the red of .is-recording (app.css), which the primary
// variant's utilities would otherwise cover, also under the pointer. A held finger neither selects nor zooms.
const RECORD = "select-none touch-manipulation [&.is-recording]:bg-bad [&.is-recording]:text-on-bad "
  + "[&.is-recording]:enabled:hover:bg-bad";

// The word as it is written when shown and said (PHP, NestJS); for those saved before the spelling was kept, its key.
export function spelling(word) {
  return word.display || word.word;
}

// "Practice your words": added to the report or the result; in a conversation it goes alone.
export function renderPracticeWords(ev) {
  const box = card();
  box.append(el("h3", HEADING, t("practice.title")), el("p", NOTE, t("practice.hint")));
  const list = el("div", LIST);
  for (const word of ev.words) list.appendChild(practiceWordItem(word, list));
  box.appendChild(list);
  $("report-box").appendChild(box);
  if (state.mode === "conversation") box.scrollIntoView({ block: "nearest" }); // the panel may have stayed further down
}

function practiceWordItem(word, list) {
  const item = el("div", WORD_ITEM);
  const status = el("p", "error hidden");
  const level = levelBar(word.level);
  item.append(el("p", SPELLING, spelling(word)), level.node,
    el("p", NOTE, t("practice.said", { produced: word.produced_ipa, expected: word.expected_ipa })),
    ...word.categories.map(categoryLine));
  const play = (source) => playWithStatus(source, status);
  const actions = buttonRow();
  if (word.has_clip) {
    actions.appendChild(button({ label: t("session.play_your_voice"), size: "sm",
      onClick: () => play(`/api/pronunciation/words/${word.id}/clip`) }));
  }
  actions.appendChild(button({ label: t("session.play_how_said"), size: "sm",
    onClick: () => play(`/api/tts?text=${encodeURIComponent(spelling(word))}`) }));
  let panelBusy = false; // the practice panel is asking for something or recording: the item cannot be removed
  const saidWell = button({ label: t("practice.said_well"), variant: "ghost", size: "sm", onClick: async () => {
    saidWell.disabled = true;
    try {
      // Only the sounds shown in this item count as a false alarm.
      const categories = word.categories.map((c) => c.id);
      await postJson(`/api/pronunciation/words/${word.id}/said-well`, { context: "list", categories });
      item.remove();
      if (list.children.length === 0) list.appendChild(el("p", NOTE, t("practice.none_left")));
    } catch (err) {
      showStatus(status, t("practice.dismiss_failed", { message: err.message }));
    } finally {
      saidWell.disabled = panelBusy;
    }
  } });
  const panelBox = el("div", PANEL_BOX);
  const practice = button({ label: t("practice.with_sentence"), variant: "primary", size: "sm", onClick: () => {
    practicePanel(word, panelBox, state.topic, {
      // After a free conversation the companion reacts as herself; after an interview, lesson or round, as interviewer.
      context: state.mode === "conversation" ? "free" : "professional",
      onLevel: level.set,
      onBusy: (busy) => {
        panelBusy = busy;
        practice.disabled = busy;
        saidWell.disabled = busy;
      },
    });
  } });
  actions.append(saidWell, practice);
  item.append(actions, status, panelBox);
  return item;
}

// Panel to practise a word with a sentence from Claude: ▶ Model, record (one click to start and another to stop),
// ↻ Another sentence and the attempt's result. It replaces the content of `container`. `topic` is the session's
// topic ("" if there is none). While a request is in progress or it records, the buttons that start one are disabled
// (the outside ones through `onBusy(true|false)`, which comes in pairs) so that two Claude sessions are never opened,
// and while it records, also ▶ Model and ↻ Another sentence (the model would be recorded over the voice, and the
// sentence would change halfway through the recording); `onLevel(level)` gets the word's level after each attempt.
// `context` ("free" or "professional") decides the tone of the line the companion reacts to the attempt with.
export function practicePanel(word, container, topic, { onLevel = () => {}, onBusy = () => {}, context = "free" } = {}) {
  const panel = el("div", PANEL);
  const status = el("p", "hint");
  const sentence = el("p", `${SENTENCE} hidden`);
  const result = el("div", RESULT);
  let current = null; // {sentence, audio_b64} of the sentence being practised
  let busy = false;
  let recording = false;
  let outsideBusy = false; // the last value onBusy received
  const play = (source, options) => playWav(source, options)
    .catch((err) => showStatus(status, t("session.play_failed", { message: err.message })));
  const model = button({ label: t("practice.model"), size: "sm",
    onClick: () => play(current.audio_b64, { visemes: current.visemes }) });
  const record = button({ label: t("practice.record"), variant: "primary", size: "sm" });
  record.classList.add(...RECORD.split(" "));
  const another = button({ label: t("practice.another"), variant: "ghost", size: "sm", onClick: () => loadSentence() });

  function refresh() {
    another.disabled = busy || recording;
    record.disabled = busy || !current;
    model.disabled = !current || recording;
    if (outsideBusy !== (busy || recording)) {
      outsideBusy = busy || recording;
      onBusy(outsideBusy);
    }
  }

  function working(value) {
    busy = value;
    refresh();
  }

  function recordingChanged(value) {
    recording = value;
    if (value) {
      state.lastAudio?.pause(); // what was playing is not recorded over
      state.exampleAudio?.pause();
      stopPracticeAudio();
      result.replaceChildren(); // a new attempt replaces the previous one
      showStatus(status, t("practice.say_it"), "hint");
    } else {
      showStatus(status, t("practice.listen_hint"), "hint"); // if it is evaluated, evaluate() changes it right after
    }
    refresh();
  }

  async function loadSentence() {
    working(true);
    result.replaceChildren();
    showStatus(status, t("practice.writing"), "hint");
    try {
      current = await postJson("/api/pronunciation/sentence", { word_id: word.id, topic });
      sentence.textContent = current.sentence;
      sentence.classList.remove("hidden");
      showStatus(status, t("practice.listen_hint"), "hint");
    } catch (err) {
      showStatus(status, t("practice.sentence_failed", { message: err.message }));
    } finally {
      working(false);
    }
  }

  async function evaluate(blob) {
    if (!current) return;
    const practiced = current;
    working(true);
    result.replaceChildren();
    showStatus(status, t("practice.evaluating"), "hint");
    try {
      const audio_b64 = await blobToBase64(blob);
      const attempt = await postJson("/api/pronunciation/attempt", { word_id: word.id, sentence: practiced.sentence, audio_b64, context });
      showStatus(status, "", "hint");
      onLevel(attempt.level);
      showAttempt(attempt, practiced);
    } catch (err) {
      showStatus(status, t("practice.attempt_failed", { message: err.message }));
    } finally {
      working(false);
    }
  }

  // The verdict is painted first; the companion's line comes after and never delays or breaks it.
  function showAttempt(attempt, practiced) {
    paintAttempt(attempt, practiced);
    const line = attempt.companion_line;
    if (!line?.text) return;
    result.appendChild(el("p", COMPANION_SAYS, line.text));
    companionReply({ face: line.face });
    sayLine(line).catch((err) => console.warn("The companion's line could not be played:", err));
  }

  // "✓ Well said" with what the level went up, or why it did not.
  function okText(attempt) {
    if (attempt.delta > 0) return t("practice.ok_gain", { delta: attempt.delta });
    // No gain and not mastered: it reached the daily cap (+6 net); without saying so, the hit would seem not to count.
    return attempt.level < 20 ? t("practice.ok_capped") : t("practice.ok");
  }

  function paintAttempt(attempt, practiced) {
    if (attempt.verdict === "unclear") {
      result.replaceChildren(tag(t("practice.unclear"), "neutral"));
      return;
    }
    if (attempt.verdict === "ok") {
      result.replaceChildren(tag(okText(attempt), "ok"));
      return;
    }
    // The server does not deduplicate: a sound may come up several times. "I said it right" marks as false alarms
    // exactly the sounds this attempt failed (the ones shown) and cancels the failure.
    const cats = [...new Set(attempt.issues.map((i) => i.category))];
    const names = cats.map((id) => attempt.issues.find((i) => i.category === id).name).join(", ");
    const actions = buttonRow();
    if (attempt.clip_b64) {
      actions.appendChild(button({ label: t("practice.your_attempt"), size: "sm",
        onClick: () => play(attempt.clip_b64, { lips: false }) }));
    }
    actions.appendChild(button({ label: t("practice.model"), size: "sm",
      onClick: () => play(practiced.audio_b64, { visemes: practiced.visemes }) }));
    const saidWell = button({ label: t("practice.said_well"), variant: "ghost", size: "sm", onClick: async () => {
      saidWell.disabled = true;
      try {
        const data = await postJson(`/api/pronunciation/words/${word.id}/said-well`, { context: "attempt", categories: cats });
        onLevel(data.word.level);
        saidWell.replaceWith(tag(t("practice.noted"), "ok"));
      } catch (err) {
        saidWell.disabled = false;
        showStatus(status, t("practice.note_failed", { message: err.message }));
      }
    } });
    actions.appendChild(saidWell);
    const params = { produced: attempt.produced_ipa, sounds: names };
    const verdict = names ? t("practice.fail_sounds", params) : t("practice.fail", params);
    result.replaceChildren(tag(verdict, "bad"), actions);
  }

  recordOnce(record, evaluate, (message) => showStatus(status, message), recordingChanged);
  panel.append(status, sentence, buttonRow(model, record, another), result);
  container.replaceChildren(panel);
  loadSentence();
  return panel;
}
