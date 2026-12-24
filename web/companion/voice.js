// The companion's voice in Profile: choose among the candidate voices of character.yaml, adjust speed, pitch, timbre,
// expressiveness and pauses, hear her with the sample sentence and save it (used in the whole app from then on).
import { currentLocale, t } from "../i18n.js";
import { el, fetchJson, sendJson, showStatus } from "../ui.js";
import { button } from "../components/button.js";
import { DISABLED, FOCUS_RING } from "../components/classes.js";
import { field, select } from "../components/field.js";
import { buttonRow, HEADING, NOTE } from "../screens/frame.js";

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js; the screens' frame is in
// screens/frame.js). A slider is the browser's own range input in the accent colour, 44 px tall (its whole height is
// the touch target).
const SLIDER = "block h-11 w-full min-w-0 cursor-pointer rounded-[10px] border-0 bg-transparent p-0 accent-accent "
  + `${FOCUS_RING} ${DISABLED}`;

const number = (value, digits) =>
  Number(value).toLocaleString(currentLocale(), { minimumFractionDigits: digits, maximumFractionDigits: digits });

// The sliders, in order: the name in the API, its label, its step and how its value is shown.
function sliderSpecs() {
  return [
    // The browser rounds the value to a multiple of the step from the minimum: with 0.05 from 0.8, 0.92 would be 0.90.
    { name: "speed", label: t("voice.speed"), step: 0.01, show: (v) => number(v, 2) },
    { name: "pitch", label: t("voice.pitch"), step: 0.5,
      show: (v) => t("voice.pitch_value", { value: `${v > 0 ? "+" : ""}${number(v, 1)}` }) },
    { name: "timbre", label: t("voice.timbre"), step: 1,
      show: (v) => t("voice.timbre_value", { value: number(v, 0) }) },
    { name: "expressiveness", label: t("voice.expressiveness"), step: 0.05, show: (v) => number(v, 2) },
    { name: "pauses", label: t("voice.pauses"), step: 0.05,
      show: (v) => t("voice.pauses_value", { value: number(v, 2) }) },
  ];
}

// A slider of `spec`: its label with its value beside it, over the range input. `show()` writes the value (also as the
// input's aria-valuetext, so a screen reader says it as shown).
function slider(spec) {
  const input = el("input", SLIDER);
  input.type = "range";
  input.id = `companion-voice-${spec.name}`;
  input.step = String(spec.step);
  const label = el("label", "text-sm font-semibold text-text", spec.label);
  label.htmlFor = input.id;
  const value = el("span", "text-sm text-muted tabular-nums");
  const head = el("div", "flex flex-wrap items-baseline justify-between gap-x-3");
  head.append(label, value);
  const node = el("div", "flex min-w-0 flex-col");
  node.append(head, input);
  const show = () => {
    const text = spec.show(input.value);
    value.textContent = text;
    input.setAttribute("aria-valuetext", text);
  };
  const clear = () => {
    value.textContent = "";
    input.removeAttribute("aria-valuetext");
  };
  input.addEventListener("input", show);
  return { ...spec, input, node, show, clear };
}

// container: the card that holds the section (it fills it); play(url): plays a wav with the companion's mouth and
// returns the <audio>.
export function initVoicePicker(container, play) {
  const picker = select({ id: "companion-voice-select" });
  const sliders = sliderSpecs().map(slider);
  const status = el("p", "hint hidden");
  let sample = "";
  let loadedCharacterId = null;
  let busy = false;
  let reloadPending = false;
  let loadSeq = 0;

  // The voice and the settings shown now, as numbers.
  const chosen = () => Object.fromEntries([["voice", picker.value],
    ...sliders.map((knob) => [knob.name, Number(knob.input.value)])]);

  const listen = button({ label: t("voice.listen"), onClick: async () => {
    loadSeq += 1;
    setVoiceBusy(true);
    showStatus(status, "", "hint");
    try {
      const query = new URLSearchParams({ text: sample, ...chosen() });
      const audio = await play(`/api/tts?${query}`);
      if (audio) await new Promise((done) => {
        audio.addEventListener("ended", done, { once: true });
        audio.addEventListener("pause", done, { once: true });
      });
    } catch (err) {
      showStatus(status, t("voice.listen_failed", { message: err.message }));
    } finally {
      setVoiceBusy(false);
    }
  } });
  const save = button({ label: t("voice.use"), variant: "primary", onClick: async () => {
    loadSeq += 1;
    setVoiceBusy(true);
    showStatus(status, t("voice.loading"), "hint");
    try {
      const payload = loadedCharacterId ? { ...chosen(), character_id: loadedCharacterId } : chosen();
      showCurrent(await sendJson("/api/companion/voice", "PUT", payload));
      showStatus(status, t("voice.saved"), "ok");
    } catch (err) {
      showStatus(status, t("voice.save_failed", { message: err.message }));
    } finally {
      setVoiceBusy(false);
    }
  } });

  function setVoiceBusy(value) {
    busy = value;
    for (const control of [picker, ...sliders.map((knob) => knob.input), listen, save]) {
      control.disabled = busy || !sample;
    }
    if (!busy && reloadPending) {
      reloadPending = false;
      load();
    }
  }

  function clearControls() {
    sample = "";
    loadedCharacterId = null;
    picker.replaceChildren();
    for (const knob of sliders) knob.clear();
  }

  function showCurrent(current) {
    picker.value = current.voice;
    for (const knob of sliders) {
      knob.input.value = String(current[knob.name]);
      knob.show();
    }
  }

  container.replaceChildren(
    el("h3", HEADING, t("voice.title")),
    el("p", NOTE, t("voice.hint")),
    field({ label: t("voice.voice"), control: picker }), ...sliders.map((knob) => knob.node), buttonRow(listen, save),
    status,
  );
  setVoiceBusy(false);

  async function load() {
    if (busy) {
      reloadPending = true;
      return;
    }
    const seq = ++loadSeq;
    try {
      const voices = await fetchJson("/api/companion/voices");
      if (seq !== loadSeq || busy) return;
      sample = voices.sample;
      loadedCharacterId = voices.character_id || null;
      picker.replaceChildren(...voices.candidates.map((option) => {
        const item = el("option", "", option.label);
        item.value = option.id;
        return item;
      }));
      // The current voice may not be among the candidates (COACH_TTS_VOICE): it is added so that it shows which one
      // plays.
      if (![...picker.options].some((option) => option.value === voices.current.voice)) {
        const item = el("option", "", t("voice.current", { voice: voices.current.voice }));
        item.value = voices.current.voice;
        picker.prepend(item);
      }
      const ranges = { speed: { min: voices.speed_min, max: voices.speed_max }, ...voices.knobs };
      for (const knob of sliders) {
        knob.input.min = String(ranges[knob.name].min);
        knob.input.max = String(ranges[knob.name].max);
      }
      showCurrent(voices.current);
      showStatus(status, "", "hint");
    } catch (err) {
      if (seq !== loadSeq || busy) return;
      clearControls();
      showStatus(status, t("voice.load_failed", { message: err.message }));
    } finally {
      if (seq === loadSeq && !busy) setVoiceBusy(false);
    }
  }

  return { load };
}
