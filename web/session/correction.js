// The "Correct what I said" editor (option A): Whisper's words, which play the learner's voice when clicked; the whole
// text, editable; and the list of changes, rebuilt while typing. It does not talk to the server: `onSubmit(text)` sends
// the correction and `onCancel()` closes it. `playClip(start, end, status)` plays that stretch of the recording and
// `playSay(text, status)` says it with the companion's voice; both paint the reason in `status` (the editor's) if they
// fail, and `playClip` returns a promise with the audio that plays (or nothing), to highlight the word while it plays.
import { t } from "../i18n.js";
import { el } from "../ui.js";
import { button } from "../components/button.js";
import { field, textArea } from "../components/field.js";
import { buttonRow, INSET, NOTE, ROW, SECTION, TAGS } from "../screens/frame.js";
import { changeWindow, transcriptChanges } from "./diff.js";

const MAX_TEXT_CHARS = 8000; // like the server's MAX_CORRECTION_CHARS
const MAX_SAY_CHARS = 200; // what /api/tts accepts

// Every class is written out whole (Tailwind finds them by scanning this file; the shared ones are in frame.js). The
// open editor sits in its card with an accent outline (`correction-editor` is its hook); the word that plays is
// highlighted (`playing`). A change reads "heard → meant": what Whisper heard struck through in red, what the learner
// meant in green, and an added or removed word as such, muted.
const EDITOR = "correction-editor flex min-w-0 flex-col gap-3 rounded-[10px] p-3 ring-2 ring-accent";
const PLAYING = "[&.playing]:bg-selected [&.playing]:ring-2 [&.playing]:ring-accent";
const CHANGE_TEXT = "m-0 min-w-0 text-sm wrap-anywhere";
const HEARD = "text-bad line-through";
const MEANT = "font-semibold text-ok-strong";
const NONE = "italic text-muted";

// "heard → meant" of a change, for the editor and for the corrected card.
export function changeText(change) {
  const line = el("p", CHANGE_TEXT);
  line.append(
    el("span", change.heard ? HEARD : NONE, change.heard || t("session.change_added")),
    " → ",
    el("span", change.meant ? MEANT : NONE, change.meant || t("session.change_removed")));
  return line;
}

// A change with its audio buttons after it (they wrap under it when they do not fit).
export function changeRow(change, ...buttons) {
  const row = el("div", ROW);
  row.append(changeText(change), ...buttons);
  return row;
}

export function correctionEditor({ words, text, retry, onSubmit, onCancel, playClip, playSay }) {
  const editor = el("div", EDITOR);
  const status = el("p", "error hidden");
  const heardTexts = words.map((w) => w.text);

  const chips = el("div", TAGS);
  for (const word of words) {
    const chip = button({ label: word.text, size: "sm", onClick: () => playChip(chip, word) });
    chip.classList.add(...PLAYING.split(" "));
    chip.title = t("correction.listen_title");
    chips.appendChild(chip);
  }

  async function playChip(chip, word) {
    for (const other of chips.children) other.classList.remove("playing");
    chip.classList.add("playing");
    const audio = await playClip(word.start, word.end, status);
    const done = () => chip.classList.remove("playing");
    if (audio instanceof HTMLMediaElement && !audio.paused) {
      audio.addEventListener("pause", done, { once: true }); // also when it ends or another audio starts
    } else {
      done(); // it failed, or another audio was asked for before this one arrived
    }
  }

  // Only one editor is open at a time (the last turn's), so its text area can have a fixed id for its label.
  const textarea = textArea({ id: "correction-text", rows: 4 });
  textarea.value = text;
  textarea.maxLength = MAX_TEXT_CHARS;

  const changesList = el("div", SECTION);
  const submit = button({ label: retry ? t("correction.submit") : t("correction.submit_reply"), variant: "primary",
    size: "sm", onClick: () => onSubmit(textarea.value) });
  const cancel = button({ label: t("correction.cancel"), variant: "ghost", size: "sm", onClick: () => onCancel() });

  function changeLine(change) {
    const { start, end } = changeWindow(words, change);
    const buttons = [button({ label: t("session.play_your_voice"), size: "sm",
      onClick: () => playClip(start, end, status) })];
    if (change.meant && change.meant.length <= MAX_SAY_CHARS) {
      buttons.push(button({ label: t("session.play_how_said"), size: "sm",
        onClick: () => playSay(change.meant, status) }));
    }
    const item = el("div", INSET);
    item.append(changeRow(change, ...buttons));
    return item;
  }

  function refresh() {
    const changes = transcriptChanges(heardTexts, textarea.value);
    if (changes.length === 0) {
      changesList.replaceChildren(el("p", NOTE, t("correction.no_changes")));
    } else {
      changesList.replaceChildren(...changes.map(changeLine));
    }
    submit.disabled = changes.length === 0 || !textarea.value.trim();
  }

  textarea.addEventListener("input", refresh);
  refresh();
  editor.append(el("p", NOTE, t("correction.words_hint")), chips,
    field({ label: t("correction.text_label"), control: textarea }),
    el("p", NOTE, t("correction.changes")), changesList, buttonRow(submit, cancel), status);
  return editor;
}
