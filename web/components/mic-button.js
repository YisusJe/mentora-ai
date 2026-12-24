// The session's round microphone, held down to talk. It captures the pointer that presses it (leaving the button while
// holding it keeps the hold going) and translates that pointer into the events of the hold-to-talk gesture
// (session/talk-gesture.js) through `onEvent`: { type: "press", x }, { type: "move", x }, { type: "release" } and
// { type: "lost" } (the pointer was cancelled, its capture lost, or the button was disabled while held). The caller
// runs the gesture and shows its phase with setPhase(phase, seconds): while it records ("recording" or
// "cancel-armed") the button grows and turns red (is-recording, app.css), and above it come the seconds and what
// releasing does now. setDisabled(disabled) turns it off and on.
import { t } from "../i18n.js";
import { DISABLED, FOCUS_RING } from "./classes.js";
import { icon } from "./icons.js";

const PHASES = ["idle", "recording", "cancel-armed"];

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js). At rest the accent with
// a soft halo; recording, the colours of .is-recording (they live in app.css, so the resting ones only apply without
// it), a larger red halo and 10 % bigger, without animation if the system asks for less motion. A finger held on it
// neither scrolls the page nor selects text.
const ROOT = "relative inline-flex shrink-0";
const BUTTON = "inline-flex size-16 shrink-0 items-center justify-center rounded-full border-0 p-0 cursor-pointer "
  + "select-none touch-none [-webkit-touch-callout:none] ring-[6px] transition-[scale,box-shadow,background-color] "
  + "duration-150 motion-reduce:transition-none not-[.is-recording]:bg-accent not-[.is-recording]:text-on-accent "
  + "not-[.is-recording]:ring-accent/20 not-[.is-recording]:enabled:hover:bg-accent-strong [&.is-recording]:scale-110 "
  + `[&.is-recording]:ring-bad/25 ${FOCUS_RING} ${DISABLED}`;
// What recording shows, floating above the button (over whatever is there, so nothing moves): a red dot, the seconds
// and what releasing does; armed to cancel, that last part in red.
const STATUS = "pointer-events-none absolute bottom-full left-1/2 z-10 mb-3 flex w-max "
  + "max-w-[min(20rem,calc(100vw-3rem))] -translate-x-1/2 items-center gap-2 rounded-full bg-card px-3 py-1 text-sm "
  + "leading-snug text-text ring-1 ring-line";
const DOT = "size-2 shrink-0 rounded-full bg-bad motion-safe:animate-pulse";
const COUNTER = "shrink-0 font-semibold tabular-nums text-bad";
const INSTRUCTION = "min-w-0 in-data-[phase=cancel-armed]:font-semibold in-data-[phase=cancel-armed]:text-bad";

function make(tagName, className) {
  const node = document.createElement(tagName);
  node.className = className;
  return node;
}

export function micButton({ id, onEvent }) {
  const node = make("div", ROOT);
  node.dataset.phase = "idle";
  // The round button itself (not called `button`, the name of the button component).
  const round = make("button", BUTTON);
  round.type = "button";
  if (id) round.id = id;
  round.setAttribute("aria-label", t("components.mic_label"));
  round.setAttribute("title", t("components.mic_label"));
  round.append(icon("mic", { size: 28 }));
  const status = make("div", STATUS);
  status.hidden = true;
  const dot = make("span", DOT);
  dot.setAttribute("aria-hidden", "true");
  const counter = make("span", COUNTER);
  counter.setAttribute("aria-hidden", "true"); // read every second it would only be noise
  const instruction = make("span", INSTRUCTION);
  status.append(dot, counter, instruction);
  node.append(status, round);

  let pointer = null; // the id of the pointer holding the button down

  round.addEventListener("pointerdown", (event) => {
    if (pointer !== null || round.disabled || event.button > 0) return; // a second finger, or not the main button
    event.preventDefault(); // no text selection and no mouse events after it
    pointer = event.pointerId;
    try {
      round.setPointerCapture(event.pointerId);
    } catch {
      // A synthetic event has no active pointer to capture: the hold still works while it stays on the button.
    }
    onEvent({ type: "press", x: event.clientX });
  });
  round.addEventListener("pointermove", (event) => {
    if (event.pointerId === pointer) onEvent({ type: "move", x: event.clientX });
  });
  const ends = (type) => (event) => {
    if (event.pointerId !== pointer) return; // e.g. the capture lost after a release, which already ended it
    pointer = null;
    onEvent({ type });
  };
  round.addEventListener("pointerup", ends("release"));
  round.addEventListener("pointercancel", ends("lost"));
  round.addEventListener("lostpointercapture", ends("lost"));
  // A long press on a touch screen would open the context menu, which takes the pointer away.
  round.addEventListener("contextmenu", (event) => event.preventDefault());

  // The instruction depends on what holds it down: the pointer (drag to cancel) or the space bar (Escape cancels).
  function setPhase(phase, seconds = 0) {
    if (!PHASES.includes(phase)) throw new Error(`Unknown microphone phase "${phase}"`);
    const live = phase !== "idle";
    node.dataset.phase = phase;
    round.classList.toggle("is-recording", live);
    status.hidden = !live;
    if (!live) return;
    counter.textContent = t("components.mic_elapsed", { minutes: Math.floor(seconds / 60),
      seconds: String(seconds % 60).padStart(2, "0") });
    if (phase === "cancel-armed") instruction.textContent = t("components.mic_release_to_cancel");
    else if (pointer === null) instruction.textContent = t("components.mic_release_or_escape");
    else instruction.textContent = t("components.mic_release_or_slide");
  }

  // A disabled button no longer follows the pointer holding it: that hold ends as a lost pointer.
  function setDisabled(disabled) {
    round.disabled = disabled;
    if (!disabled || pointer === null) return;
    const held = pointer;
    pointer = null;
    try {
      round.releasePointerCapture(held);
    } catch {
      // Nothing was captured (a synthetic event): there is nothing to release.
    }
    onEvent({ type: "lost" });
  }

  return { node, setPhase, setDisabled };
}
