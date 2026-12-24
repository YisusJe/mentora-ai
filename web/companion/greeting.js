// The companion on the start screen: her standing and her greeting, said aloud once she is on screen.
import { $ } from "../ui.js";
import { loadStanding, companionGreet, companionStatus, companionReply } from "./companion.js";
import { state } from "../session/state.js";
import { sayLine, stopPracticeAudio } from "../session/audio.js";

// shown (only when the page loads): the promise of initCompanion; the greeting is said aloud once she is on screen.
let standingSeq = 0;

export function refreshStanding(shown = null) {
  const seq = ++standingSeq;
  const token = greeting.token;
  loadStanding().then((data) => {
    if (!data || seq !== standingSeq) return;
    companionGreet(data);
    if (shown) sayGreeting(data.greeting, shown, token);
  });
}

// The start screen's greeting aloud, with the tone of her face. Without the companion on screen it does not play (the
// greeting is not seen). If the browser does not let audio play until the page is touched, it plays after the first
// click or key, if the start screen is still shown and nothing else has played; starting a session silences it
// (cancelGreeting).
const greeting = { token: 0, audio: null, stopWaiting: null };

function onSetupScreen() {
  return !$("setup").classList.contains("hidden");
}

async function sayGreeting(line, companionShown, token = greeting.token) {
  if (!line?.text || !(await companionShown) || token !== greeting.token || !onSetupScreen()) return;
  try {
    greeting.audio = await sayLine(line);
  } catch (err) {
    if (err.blocked && token === greeting.token) sayGreetingOnGesture(err.audio, line.face);
    else console.warn("The companion's greeting could not be said:", err);
  }
}

function sayGreetingOnGesture(audio, face) {
  greeting.audio = audio;
  const types = ["click", "keydown"];
  const retry = () => {
    greeting.stopWaiting();
    // After the gesture's handlers: if it was the start button, the session has cancelled it already.
    setTimeout(() => {
      if (greeting.audio !== audio || state.practiceAudio !== audio || !onSetupScreen()) return;
      companionReply({ face });
      audio.play().catch(() => {});
    }, 0);
  };
  greeting.stopWaiting = () => {
    for (const type of types) document.removeEventListener(type, retry, true);
    greeting.stopWaiting = null;
  };
  for (const type of types) document.addEventListener(type, retry, true);
}

export function cancelGreeting() {
  greeting.token += 1;
  greeting.stopWaiting?.();
  if (greeting.audio && state.practiceAudio === greeting.audio) stopPracticeAudio();
  greeting.audio = null;
}

// After an attempt made from the pronunciation tab: only the standing, without a greeting or changing the bubble.
export function refreshStatus() {
  const seq = ++standingSeq;
  loadStanding().then((data) => {
    if (!data || seq !== standingSeq) return;
    companionStatus(data);
  }).catch(() => {});
}
