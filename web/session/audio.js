// Audio playback: the companion's voice (replies, short lines, the lesson example) and the clips of the user's voice.
import { t } from "../i18n.js";
import { $, showStatus, responseError } from "../ui.js";
import { companionSpeak } from "../companion/companion.js";
import { state } from "./state.js";

export function turnClipUrl(turnId, start, end) {
  return `/api/turns/${turnId}/clip?start=${start.toFixed(2)}&end=${end.toFixed(2)}`;
}

export function sayUrl(text) {
  return `/api/tts?text=${encodeURIComponent(text)}`;
}

// A short line of the companion with a face (the greeting, a reaction): with that face's tone and its visemes, so the
// mouth moves even when the browser does not yet allow measuring the volume (before the first click). If the audio is
// stopped or another one is asked for while it arrives, it does not play (returns undefined).
export async function sayLine(line) {
  const request = ++state.practiceAudioRequest;
  let response;
  try {
    response = await fetch(`/api/companion/say?text=${encodeURIComponent(line.text)}&face=${encodeURIComponent(line.face ?? "")}`);
  } catch {
    throw new Error(t("ui.server_down"));
  }
  if (!response.ok) throw await responseError(response);
  const said = await response.json();
  if (request !== state.practiceAudioRequest) return undefined;
  return playWav(said.audio_b64, { visemes: said.visemes });
}

// Plays a wav with playWav and paints the reason in `status` if it fails (or clears it if it plays). Resolves with the
// audio that plays (nothing if it fails or if another one was asked for first).
export function playWithStatus(source, status, options) {
  return playWav(source, options)
    .then((audio) => {
      showStatus(status, "");
      return audio;
    })
    .catch((err) => showStatus(status, t("session.play_failed", { message: err.message })));
}

export function stopPracticeAudio() {
  state.practiceAudioRequest += 1; // e.g. when switching tabs: what was still downloading no longer plays
  const audio = state.practiceAudio;
  if (!audio) return;
  audio.pause();
  if (audio.src.startsWith("blob:")) URL.revokeObjectURL(audio.src);
  state.practiceAudio = null;
}

// The learner's recorded clip ("/api/…/clip"): it is their voice, not the companion's.
function isOwnClip(source) {
  return source.startsWith("/api/") && source.split("?")[0].endsWith("/clip");
}

// Plays a wav: in base64 (from an event or a response) or from an API URL ("/api/…"). Rejects with the reason.
// If the audio is stopped (stopPracticeAudio) or another one is asked for while it downloads, this one no longer plays.
// If it is the companion's voice, her mouth follows it: with `visemes` if they come and otherwise by volume. The
// learner's recording (their `/clip` fragments or `lips: false`) does not move her mouth.
export async function playWav(source, { visemes = null, lips = !isOwnClip(source) } = {}) {
  // With speakers, the microphone would record the audio over the attempt.
  if (state.practiceRecording) throw new Error(t("session.finish_recording_first"));
  let src = `data:audio/wav;base64,${source}`;
  if (source.startsWith("/api/")) {
    const request = ++state.practiceAudioRequest;
    let response;
    try {
      response = await fetch(source);
    } catch {
      throw new Error(t("ui.server_down"));
    }
    if (!response.ok) throw await responseError(response);
    const blob = await response.blob();
    if (request !== state.practiceAudioRequest) return;
    src = URL.createObjectURL(blob);
  }
  state.lastAudio?.pause();
  state.exampleAudio?.pause();
  stopPracticeAudio();
  const audio = new Audio(src);
  state.practiceAudio = audio;
  if (lips) companionSpeak(audio, visemes);
  try {
    await audio.play();
  } catch (err) {
    // blocked: the browser does not let audio play until the page is touched (the greeting retries it with `audio`).
    throw Object.assign(new Error(t("session.browser_cannot_play")),
      { audio, blocked: err?.name === "NotAllowedError" });
  }
  return audio;
}

export function playAudio(b64, mime, visemes = null) {
  state.lastAudio?.pause(); // e.g. her old reply, if the new one (to a corrected turn) arrives while it plays
  state.exampleAudio?.pause();
  stopPracticeAudio();
  state.lastAudio = new Audio(`data:${mime};base64,${b64}`);
  state.lastVisemes = visemes;
  companionSpeak(state.lastAudio, visemes);
  state.lastAudio.play().catch(() => {});
  $("replay-btn").disabled = false;
}

// Her reply came without a voice (in a class, one that is only code): her earlier reply stops and "Replay audio" is off,
// so it never plays an answer that is no longer the last one.
export function forgetLastAudio() {
  state.lastAudio?.pause();
  state.lastAudio = null;
  state.lastVisemes = null;
  $("replay-btn").disabled = true;
}

export function playExample(b64, mime, visemes = null) {
  state.lastAudio?.pause();
  state.exampleAudio?.pause();
  stopPracticeAudio();
  state.exampleAudio = new Audio(`data:${mime};base64,${b64}`);
  companionSpeak(state.exampleAudio, visemes);
  state.exampleAudio.play().catch(() => {});
}
