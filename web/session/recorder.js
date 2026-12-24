// Recording from the microphone: the turn of the session (hold to talk, driven by the gesture in session.js) and a
// practice sentence (click to start and click to stop).
import { t } from "../i18n.js";
import { companionIdle, companionListening, companionThinking } from "../companion/companion.js";
import { state, MAX_RECORDING_MS, PRACTICE_MAX_RECORDING_MS } from "./state.js";
import { addMessage, setBusy } from "./chat.js";

export async function ensureMic() {
  if (state.stream) return state.stream;
  try {
    state.stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    return state.stream;
  } catch {
    throw new Error(t("session.no_mic"));
  }
}

// Recording with `button` (outside the session: the practice sentence): one click starts and another stops (also with
// Enter or the space bar, like any button); after PRACTICE_MAX_RECORDING_MS it stops by itself. When it stops,
// `onBlob(blob)` gets the recording; `onError(text)`, the failures (no microphone or no audio), and
// `onRecording(true|false)`, when it starts and ends. It uses the same microphone as the session. There is only one
// practice recording at a time: starting another, switching tabs or leaving cancels it without evaluating it
// (cancelPracticeRecording), and if the button is no longer on the page it is not evaluated either.
export function recordOnce(button, onBlob, onError = () => {}, onRecording = () => {}) {
  let recorder = null;
  let starting = false; // waiting for the microphone (e.g. the first permission): clicks do nothing
  let stopping = false; // stop asked for and onstop has not arrived yet: a click does not start another recording
  let timer = null;
  const stop = (deliver) => {
    if (!recorder) return;
    clearTimeout(timer);
    const current = recorder;
    recorder = null;
    stopping = true;
    if (state.practiceRecording === cancel) state.practiceRecording = null;
    current.deliver = deliver;
    current.stop();
  };
  const cancel = () => stop(false);
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", async () => {
    if (recorder) {
      stop(true);
      return;
    }
    if (button.disabled || starting || stopping) return;
    starting = true;
    const epoch = state.practiceEpoch; // if it is cancelled while the microphone arrives (tab switch), nothing records
    let stream;
    try {
      stream = await ensureMic();
    } catch (err) {
      onError(err.message);
      return;
    } finally {
      starting = false;
    }
    if (epoch !== state.practiceEpoch || !button.isConnected || button.disabled) return;
    cancelPracticeRecording();
    const parts = [];
    let current;
    try {
      current = new MediaRecorder(stream);
      current.ondataavailable = (ev) => { if (ev.data.size > 0) parts.push(ev.data); };
      current.onstop = () => {
        stopping = false;
        if (recorder === current) { // it stopped by itself (e.g. the microphone was unplugged): not evaluated
          recorder = null;
          clearTimeout(timer);
          if (state.practiceRecording === cancel) state.practiceRecording = null;
          onError(t("practice.recording_cut"));
        }
        button.classList.remove("is-recording");
        button.setAttribute("aria-pressed", "false");
        button.textContent = t("practice.record");
        onRecording(false);
        if (!current.deliver || !button.isConnected) return;
        if (parts.length === 0) onError(t("session.no_speech"));
        else onBlob(new Blob(parts, { type: current.mimeType }));
      };
      current.start();
    } catch {
      onError(t("practice.recording_failed"));
      return;
    }
    recorder = current;
    state.practiceRecording = cancel;
    button.classList.add("is-recording");
    button.setAttribute("aria-pressed", "true");
    button.textContent = t("practice.recording");
    onRecording(true);
    timer = setTimeout(() => stop(true), PRACTICE_MAX_RECORDING_MS);
  });
}

// Cancels the practice recording in progress, if there is one, without evaluating it, and the one waiting for the
// microphone.
export function cancelPracticeRecording() {
  state.practiceEpoch += 1;
  state.practiceRecording?.();
}

// Records the turn once the microphone is ready, unless the key or the button was released meanwhile (stopRecording
// sets `state.wantRecording` to false). `onMaxDuration()` runs after MAX_RECORDING_MS and `onStopped()` when the
// recorder stops by itself (e.g. the microphone was unplugged): both go through the gesture (session.js), whose effect
// stops the recording. It resolves once it records or has given up, and rejects if the MediaRecorder cannot start;
// how the button looks is up to the caller.
export async function startRecording({ onMaxDuration, onStopped }) {
  if (state.recording || state.busy || state.finished || !state.ws) return;
  const stream = await ensureMic().catch((err) => { addMessage("system error", err.message); return null; });
  // Released before the microphone was ready, or an earlier press, also waiting for it, is already recording.
  if (!stream || !state.wantRecording || state.recording) return;
  // Each recording keeps its own audio: one that was stopped hands it over later, when the next may have started.
  const chunks = [];
  const recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (e) => { if (e.data.size > 0) chunks.push(e.data); };
  recorder.onstop = () => {
    if (recorder === state.recorder && state.recording) {
      // It stopped by itself: the hold ends as if its pointer were lost, and the gesture's effect stops the recording
      // here (sent or dropped); if nothing did, it is sent.
      onStopped();
      if (state.recording) stopRecording();
    }
    if (recorder.deliver) sendRecording(chunks, recorder.mimeType);
  };
  recorder.start();
  state.recorder = recorder;
  state.recording = true;
  companionListening();
  state.maxTimer = setTimeout(onMaxDuration, MAX_RECORDING_MS);
}

// Stops the turn's recording (and one still waiting for the microphone). With `deliver` it is sent once the
// MediaRecorder hands it over; without it, it is dropped: nothing is sent nor counted, and the companion, who was
// listening, goes back to rest.
export function stopRecording({ deliver = true } = {}) {
  state.wantRecording = false;
  if (!state.recording) return;
  clearTimeout(state.maxTimer);
  state.recording = false;
  state.recorder.deliver = deliver;
  if (state.recorder.state !== "inactive") state.recorder.stop(); // inactive: it stopped by itself (its onstop runs)
  if (!deliver) companionIdle(state.mode);
}

async function sendRecording(chunks, mimeType) {
  if (!state.ws) return;
  setBusy(true);
  companionThinking();
  try {
    const audio_b64 = await blobToBase64(new Blob(chunks, { type: mimeType }));
    const ws = state.ws;
    if (!ws) throw new Error("not connected"); // caught below: the learner sees the generic message
    if (!state.retryNext) {
      state.previousRetryPrompt = state.retryPrompt;
      state.retryPrompt = state.lastPartnerLine;
    }
    ws.send(JSON.stringify({ type: "turn", retry: state.retryNext, audio_b64 }));
  } catch {
    setBusy(false);
    companionIdle(state.mode);
    addMessage("system error", t("session.send_failed"));
  }
}

export function blobToBase64(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });
}
