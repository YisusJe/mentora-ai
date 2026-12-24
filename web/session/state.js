// The state shared by the session modules, and the constants they use.
import { $ } from "../ui.js";

export const MAX_RECORDING_MS = 300000;
export const PRACTICE_MAX_RECORDING_MS = 30000; // a practice sentence lasts a few seconds

export const state = {
  ws: null,
  stream: null,
  recorder: null,
  wantRecording: false,
  recording: false,
  busy: false,
  retryNext: false,
  lastPartnerLine: "",
  retryPrompt: "",
  previousRetryPrompt: "", // the retryable question before the last turn (in case it was a request to repeat)
  answered: 0, // answers that count, according to the last `progress`
  lastAudio: null,
  lastVisemes: null, // the visemes of the last reply, so that "Replay audio" also moves the companion's mouth
  exampleAudio: null,
  practiceAudio: null, // audio of "Practice your words" (your voice, how it's said, the model or your attempt), and the
  // class's voice (class-panel.js)
  practiceAudioRequest: 0, // goes up when audio stops or another is asked for: one still downloading no longer plays
  practiceRecording: null, // cancels the practice recording in progress (recordOnce), if there is one
  practiceEpoch: 0, // goes up on cancel: a recording that was waiting for the microphone no longer starts
  maxTimer: null,
  cards: new Map(),
  transcripts: new Map(), // turn_id → `transcript` event, to paint it again with what was measured
  youNodes: new Map(), // turn_id → its "you" message in the log
  summaryTags: new Map(), // turn_id → the tag under that message ({node, set}: feedback-summary.js, summaryTag)
  marks: new Map(), // turn_id → measured marks of the turn ({doubtful, pron})
  whisperWords: new Map(), // turn_id → Whisper's words of the turn (aligned with the audio; never replaced)
  lastTurnId: null, // the last turn: the only one that can be corrected
  lastTurnPrompt: "", // the line it answered (retryable again if a correction stops it asking to repeat)
  lastPartnerNode: null, // the companion's last bubble: her reply to a corrected turn replaces it
  correcting: null, // the correction in progress: {turnId, accepted} (accepted: `transcript_corrected` arrived)
  topic: "", // the session's topic, for the practice sentences
  mode: "conversation", // "conversation", "interview", "lesson", "story" or "class"
  immersion: false,
  sessionOpen: false,
  finished: false, // the interview or the lesson finished: no more talking
  reportReceived: false, // the interview's report or the lesson's result arrived
  ending: false, // End was pressed and the report or the result is awaited before `ended`
  sessionEnded: false,
  orphanEnded: false, // a session that opened while the user was on the start screen was already asked to close
  pron: {
    words: null, // words of the last loaded history (null: not loaded yet, or it failed)
    trainingId: null, // the word being trained: its row has the accent ring (ring-2 ring-accent)
    busy: 0, // requests in progress of the training or of Remove (Train, Next pending and Remove wait)
    loads: 0, // number of the last history load: a late answer does not overwrite a newer one
  },
};

export function practicing() {
  return !$("practice").classList.contains("hidden");
}
