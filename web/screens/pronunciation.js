// The pronunciation tab: the history of words with their level, "your sounds" and training a word with sentences.
import { t } from "../i18n.js";
import { $, el, showStatus, fetchJson, notInitialized } from "../ui.js";
import { button } from "../components/button.js";
import { card } from "../components/card.js";
import { FOCUS_RING } from "../components/classes.js";
import { levelBar } from "../components/level-bar.js";
import { tag } from "../components/tag.js";
import { state } from "../session/state.js";
import { playWithStatus, stopPracticeAudio } from "../session/audio.js";
import { cancelPracticeRecording } from "../session/recorder.js";
import { categoryNames } from "../session/feedback.js";
import { practicePanel, spelling } from "../session/practice-words.js";
import { buttonRow, CARD_HEAD, COLUMN, FAILURE, HEADING, headRow, NOTE, SECTION, SECTION_TITLE, TAGS, TEXT } from "./frame.js";

// Every class is written out whole (Tailwind finds them by scanning this file; the screens' frame is in frame.js).
// "Your sounds": the table keeps one line per cell and, when it does not fit, scrolls inside its box, never the page.
const HEAD_CELL = "whitespace-nowrap px-3 py-2 text-left font-semibold text-muted";
const CELL = "whitespace-nowrap border-t border-line px-3 py-2 text-left align-middle";
// Its box takes the focus ring: the browser makes it a Tab stop when it scrolls, so the keyboard can scroll it.
const SCROLLER = `min-w-0 overflow-x-auto ${FOCUS_RING}`;
// The word being trained: its row and the training card carry an accent outline.
const SELECTED = ["ring-2", "ring-accent"];

// The tone and label key of a sound's status tag, by the neutral status code the server sends.
const SOUND_TONES = { weak: "bad", improving: "accent", mastered: "ok" };
const SOUND_STATUS_KEYS = {
  weak: "pronunciation.status_weak",
  improving: "pronunciation.status_improving",
  mastered: "pronunciation.status_mastered",
};

// Set by initPronunciation.
let onAttempt = notInitialized("initPronunciation");

// Builds the tab: its title with "next pending", the training card (hidden until a word is trained), the history and
// "your sounds".
export function mountPronunciation(panel) {
  const head = headRow(t("pronunciation.title"),
    button({ label: t("pronunciation.next_pending"), variant: "primary", id: "pron-next-btn" }));
  const status = el("p", "hint hidden");
  status.id = "pron-status";
  const train = card({ id: "pron-train" });
  train.classList.add("hidden", ...SELECTED);
  const list = el("div", "flex min-w-0 flex-col gap-3");
  list.id = "pron-list";
  const sounds = el("div", "min-w-0");
  sounds.id = "pron-sounds";
  const soundsCard = card();
  soundsCard.append(el("h3", HEADING, t("pronunciation.your_sounds")), sounds);
  const column = el("div", COLUMN);
  column.append(head, el("p", NOTE, t("pronunciation.hint")), status, train, list, soundsCard);
  panel.append(column);
}

// --- The history of words, "your sounds" and the training with sentences of the user's field ---

export function showPronStatus(text, kind = "hint") {
  showStatus($("pron-status"), text, kind);
}

function markSelected(row, selected) {
  for (const name of SELECTED) row.classList.toggle(name, selected);
}

// While a request is in progress (the training's sentence or attempt, or Remove), Train, Next pending and Remove do not
// start another one: so two Claude sessions are never opened and a word is never removed halfway through an attempt.
// It is a counter because Remove and the practice panel can overlap.
function changePronBusy(delta) {
  state.pron.busy += delta;
  const busy = state.pron.busy > 0;
  $("pron-next-btn").disabled = busy;
  for (const action of $("pron-list").querySelectorAll(".pron-action")) action.disabled = busy;
}

// Asks for the history when the tab opens and after each change (Remove or an attempt).
export async function loadPronunciation() {
  const load = ++state.pron.loads;
  let data;
  try {
    data = await fetchJson("/api/pronunciation/words");
  } catch (err) {
    if (load !== state.pron.loads) return;
    state.pron.words = null;
    $("pron-list").replaceChildren(el("p", FAILURE, t("pronunciation.load_failed", { message: err.message })));
    $("pron-sounds").replaceChildren();
    return;
  }
  if (load !== state.pron.loads) return; // a newer load was asked for already
  state.pron.words = data.words;
  renderPronWords(data.words);
  renderPronSounds(data.sounds);
}

function renderPronWords(words) {
  if (words.length === 0) {
    $("pron-list").replaceChildren(el("p", NOTE, t("pronunciation.no_words")));
    return;
  }
  $("pron-list").replaceChildren(...words.map(pronRow));
}

// The history does not say whether the turn's wav is still on disk: without a turn or times there is no clip; if the
// file is missing, the server answers 404 with the reason and it shows in the row.
function hasClip(word) {
  return word.turn_id !== null && word.clip_start !== null && word.clip_end !== null;
}

function soundedSaid(word) {
  return t("pronunciation.sounded_said", { produced: word.produced_ipa || "—", expected: word.expected_ipa });
}

// A row of the history, on its own card: the word with its level (and "mastered"), the level bar, how it sounded and
// how it is said, its sounds, and Train, ▶ Your voice (if there is a clip) and Remove. Each action is named after the
// word, so the rows can be told apart.
function pronRow(word) {
  const row = card();
  row.dataset.wordId = String(word.id);
  markSelected(row, word.id === state.pron.trainingId);
  const head = el("div", `${CARD_HEAD} items-center`);
  const tags = el("div", TAGS);
  tags.append(tag(t("ui.level", { level: word.level }), "accent"));
  if (word.status === "mastered") tags.append(tag(t("pronunciation.mastered"), "ok"));
  head.append(el("span", "min-w-0 text-lg font-bold wrap-anywhere", spelling(word)), tags);
  const status = el("p", "error hidden");
  row.append(head, levelBar(word.level).node, el("p", NOTE, soundedSaid(word)));
  if (word.categories.length > 0) {
    row.append(el("p", NOTE, t("pronunciation.sounds", { names: categoryNames(word.categories) })));
  }
  const train = button({ label: t("pronunciation.train"), size: "sm", onClick: () => trainWord(word) });
  train.setAttribute("aria-label", t("pronunciation.train_label", { word: spelling(word) }));
  const remove = button({ label: t("pronunciation.remove"), variant: "danger", size: "sm",
    onClick: () => removeWord(word) });
  remove.setAttribute("aria-label", t("pronunciation.remove_label", { word: spelling(word) }));
  for (const action of [train, remove]) {
    action.classList.add("pron-action"); // what changePronBusy disables
    action.disabled = state.pron.busy > 0;
  }
  const actions = buttonRow(train);
  if (hasClip(word)) {
    const play = button({ label: t("session.play_your_voice"), variant: "ghost", size: "sm",
      onClick: () => playWithStatus(`/api/pronunciation/words/${word.id}/clip`, status) });
    play.setAttribute("aria-label", t("pronunciation.listen_label", { word: spelling(word) }));
    actions.append(play);
  }
  actions.append(remove);
  row.append(actions, status);
  return row;
}

function soundCount(sound) {
  const words = t("pronunciation.word_count", { count: sound.words });
  const pending = t("pronunciation.pending_count", { count: sound.pending });
  return `${words} (${pending})`;
}

// "Your sounds": one row per sound of the catalogue with words in the history. Its status comes from the server.
function renderPronSounds(sounds) {
  if (sounds.length === 0) {
    $("pron-sounds").replaceChildren(el("p", NOTE, t("pronunciation.no_sounds")));
    return;
  }
  const head = el("tr");
  for (const title of [t("pronunciation.sound"), t("pronunciation.words"), t("pronunciation.status")]) {
    const cell = el("th", HEAD_CELL, title);
    cell.scope = "col";
    head.appendChild(cell);
  }
  const thead = el("thead");
  thead.appendChild(head);
  const body = el("tbody");
  for (const sound of sounds) {
    const row = el("tr");
    const status = el("td", CELL);
    const statusKey = Object.hasOwn(SOUND_STATUS_KEYS, sound.status) ? SOUND_STATUS_KEYS[sound.status] : null;
    const tone = Object.hasOwn(SOUND_TONES, sound.status) ? SOUND_TONES[sound.status] : "neutral";
    status.append(tag(statusKey ? t(statusKey) : sound.status, tone));
    row.append(el("td", CELL, sound.name), el("td", CELL, soundCount(sound)), status);
    body.appendChild(row);
  }
  const table = el("table", "w-full border-collapse text-sm text-text");
  table.append(thead, body);
  const scroller = el("div", SCROLLER);
  scroller.append(table);
  $("pron-sounds").replaceChildren(scroller);
}

// The explanation of a sound, from the server ("" if the category is no longer in the catalogue: then only its name).
function soundExplanation(category) {
  const line = el("p", TEXT);
  line.append(el("span", "font-semibold", category.name));
  if (category.explanation) line.append(`: ${category.explanation}`);
  return line;
}

// Training a word: the explanation of its sounds, "hear the difference" and the practice panel with a random sentence
// of the user's field (topic ""). The history is reloaded after each attempt.
function trainWord(word) {
  stopPracticeAudio();
  showPronStatus("");
  state.pron.trainingId = word.id;
  for (const row of $("pron-list").children) markSelected(row, row.dataset.wordId === String(word.id));
  const box = $("pron-train");
  const status = el("p", "error hidden");
  const level = levelBar(word.level);
  const listen = buttonRow(
    button({ label: t("pronunciation.play_word"), size: "sm",
      onClick: () => playWithStatus(`/api/tts?text=${encodeURIComponent(spelling(word))}`, status) }),
    button({ label: t("pronunciation.play_sound"), size: "sm",
      onClick: () => playWithStatus(`/api/pronunciation/words/${word.id}/sound`, status) }));
  const difference = el("div", SECTION);
  difference.append(el("h4", SECTION_TITLE, t("pronunciation.hear_difference")), listen);
  const panelBox = el("div", "empty:hidden");
  box.replaceChildren(el("h3", "m-0 text-xl font-bold wrap-anywhere", spelling(word)), level.node,
    el("p", NOTE, soundedSaid(word)), ...word.categories.map(soundExplanation), difference, status, panelBox);
  box.classList.remove("hidden");
  practicePanel(word, panelBox, "", {
    context: "free",
    onLevel: (value) => {
      level.set(value);
      loadPronunciation();
      onAttempt();
    },
    onBusy: (busy) => changePronBusy(busy ? 1 : -1),
  });
  box.scrollIntoView({ block: "nearest" });
}

function closeTraining() {
  stopPracticeAudio();
  cancelPracticeRecording();
  state.pron.trainingId = null;
  $("pron-train").replaceChildren();
  $("pron-train").classList.add("hidden");
}

async function removeWord(word) {
  if (!confirm(t("pronunciation.confirm_remove", { word: spelling(word) }))) return;
  showPronStatus("");
  changePronBusy(1);
  try {
    await fetchJson(`/api/pronunciation/words/${word.id}`, { method: "DELETE" });
    if (word.id === state.pron.trainingId) closeTraining();
  } catch (err) {
    showPronStatus(t("pronunciation.remove_failed", { word: spelling(word), message: err.message }), "error");
  } finally {
    changePronBusy(-1);
    loadPronunciation();
  }
}

// "Next pending": the first pending word (the one with the lowest level) that is not being trained already; if it is
// the only one, it is trained again with another sentence.
function trainNextPending() {
  const words = state.pron.words;
  if (!words) {
    showPronStatus(t("pronunciation.not_loaded"), "error");
    return;
  }
  const pending = words.filter((w) => w.status === "pending");
  const next = pending.find((w) => w.id !== state.pron.trainingId) ?? pending[0];
  if (!next) {
    showPronStatus(words.length > 0 ? t("pronunciation.all_mastered") : t("pronunciation.no_pending"));
    return;
  }
  trainWord(next);
}

// Registers "next pending". `onAttempt()` runs after each practice attempt made from this tab.
export function initPronunciation(callbacks) {
  ({ onAttempt } = callbacks);
  $("pron-next-btn").addEventListener("click", trainNextPending);
}
