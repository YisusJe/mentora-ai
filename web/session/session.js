// The practice session: records with MediaRecorder and talks to the server over the WebSocket.
import { t } from "../i18n.js";
import { $, notInitialized } from "../ui.js";
import { micButton } from "../components/mic-button.js";
import { companionIdle, companionMood, companionReply, companionSpeak, companionThinking } from "../companion/companion.js";
import { state, practicing } from "./state.js";
import { forgetLastAudio, playAudio, stopPracticeAudio } from "./audio.js";
import { cancelPracticeRecording, ensureMic, startRecording, stopRecording } from "./recorder.js";
import { IDLE, talkGesture } from "./talk-gesture.js";
import { addMessage, endingLabel, finishedLabel, followChat, initChat, onTranscript, refreshAsk, setBusy, setStatus, showProgress } from "./chat.js";
import { renderMarkdown } from "../markdown.js";
import { closeCorrections, issueTitle, onRepeatRequest, onRepeatUndone, onTranscriptCorrected, rejectCorrection, renderFeedback, revealFeedback, showInPanel } from "./feedback.js";
import { pendingCard, renderLessonCard, renderLessonResult, renderReport, renderStoryHelp, renderStoryResult } from "./results.js";
import { renderPracticeWords } from "./practice-words.js";
import { renderClassBox, resetClass, stopAppPoll, stopNarration } from "./class-panel.js";
import { closeFeedbackSheet, feedbackSheetOpen, initLayout, questionsCollapsed, resetLayout, showHelp, showSummary } from "./layout.js";

// Set by initSession: what the session needs from the code outside it.
let onSetup = notInitialized("initSession");
let cancelGreeting = notInitialized("initSession");
let setNavEnabled = notInitialized("initSession");

// Hold to talk: the microphone (built by initSession) and the one gesture that the button and the space bar both feed
// (talk-gesture.js). While it records, `ticker` repaints the seconds counted from `recordingSince`.
let mic = null;
let gesture = IDLE;
let ticker = null;
let recordingSince = 0;

// Runs `event` through the gesture and its effect through the recorder: "start" records (once the microphone is
// ready, unless it was released meanwhile), "send" stops and sends the turn and "cancel" stops without sending it.
// While the feedback sheet is open nothing starts recording: it is modal, and the microphone is behind it. In a class,
// starting to talk stops the companion reading it (her voice would go into the recording).
function talk(event) {
  if (event.type === "press" && feedbackSheetOpen()) return;
  const { state: next, effect } = talkGesture(gesture, event);
  gesture = next;
  if (effect === "start") {
    stopNarration();
    state.wantRecording = true;
    startRecording({ onMaxDuration: () => talk({ type: "timeout" }), onStopped: () => talk({ type: "lost" }) })
      .then(showTalk, () => {
        // The MediaRecorder could not start (e.g. the microphone is busy or gone): the hold ends, nothing recorded.
        addMessage("system error", t("session.recording_failed"));
        talk({ type: "lost" });
      });
  } else if (effect === "send") {
    stopRecording();
  } else if (effect === "cancel") {
    stopRecording({ deliver: false });
  }
  showTalk();
}

// Ends a hold without sending it (as Escape does): nothing is recorded behind a session that closed or was left.
function abortTalk() {
  talk({ type: "escape" });
}

// The microphone shows the gesture's phase only while it really records: while the microphone is still being
// obtained, or when there was nothing to record (busy), it stays at rest.
function showTalk() {
  if (state.recording && ticker === null) {
    recordingSince = Date.now();
    ticker = setInterval(showTalk, 1000);
  } else if (!state.recording && ticker !== null) {
    clearInterval(ticker);
    ticker = null;
  }
  mic.setPhase(state.recording ? gesture.phase : "idle", Math.floor((Date.now() - recordingSince) / 1000));
}

// "End" and, on narrow screens, the session bar's back arrow, which does the same: they are turned off and named
// together.
function setEndDisabled(disabled) {
  $("end-btn").disabled = disabled;
  $("session-back").disabled = disabled;
}

function setEndLabel(text) {
  $("end-btn").textContent = text;
  $("session-back").setAttribute("aria-label", text);
  $("session-back").setAttribute("title", text);
}

// The session bar's title: the mode and, when there is one, what it is about (the conversation's topic, the lesson's,
// the story's or the class's title).
function modeLabel(mode) {
  if (mode === "interview") return t("session.mode_interview");
  if (mode === "lesson") return t("session.mode_lesson");
  if (mode === "story") return t("session.mode_story");
  if (mode === "class") return t("session.mode_class");
  return t("session.mode_conversation");
}

function showSessionTopic(topic) {
  const node = $("session-topic");
  node.textContent = topic;
  node.setAttribute("title", topic); // a long one is cut off
  node.classList.toggle("hidden", !topic);
}

function connect() {
  return new Promise((resolve, reject) => {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${scheme}://${location.host}/ws/session`);
    ws.onopen = () => { state.ws = ws; resolve(ws); };
    ws.onerror = () => reject(new Error(t("session.connect_failed")));
    ws.onclose = () => {
      state.ws = null;
      state.sessionOpen = false;
      setStatus(t("shell.disconnected"));
      if (practicing()) {
        state.busy = false;
        abortTalk(); // without a connection, what is being recorded could not be sent
        companionIdle(state.mode);
        mic.setDisabled(true);
        setEndDisabled(false);
        closeCorrections(); // without a connection nothing can be corrected
        refreshAsk();
        revealFeedback(); // in immersion, what arrived does not stay hidden
        addMessage("system error", t("session.connection_lost"));
      }
    };
    ws.onmessage = (msg) => handleEvent(JSON.parse(msg.data));
  });
}

const SESSION_EVENTS = new Set(["session", "reply_text", "reply_audio", "transcript", "transcript_corrected", "feedback",
  "progress", "practice_words"]);

function handleEvent(ev) {
  if (SESSION_EVENTS.has(ev.type) && !practicing()) {
    // Orphan session: the user went back to the start screen before the server finished opening it. It is closed once
    // and nothing is painted.
    if (!state.orphanEnded && state.ws) {
      state.orphanEnded = true;
      state.ws.send(JSON.stringify({ type: "end" }));
    }
    return;
  }
  switch (ev.type) {
    case "session":
      state.sessionOpen = true;
      setEndDisabled(false); // a lesson's card arrives before the session: until now there was nothing to end
      setStatus(t("session.status_session", { id: ev.session_id }));
      if (state.mode === "conversation") companionMood(ev.base_face);
      companionIdle(state.mode);
      break;
    case "lesson_pending":
      setEndDisabled(true); // the card takes a few seconds: there is no session to end yet
      $("lesson-box").replaceChildren(pendingCard(t("session.lesson_preparing_card")));
      showHelp(true); // on narrow screens the lesson's card is read in the help panel, open
      setStatus(t("session.lesson_preparing"));
      break;
    case "lesson":
      renderLessonCard(ev);
      showHelp(true);
      showSessionTopic(ev.title);
      showProgress(0, ev.card.practice_questions.length);
      break;
    case "reply_text":
      state.lastPartnerLine = ev.text;
      // Her reply to the corrected turn takes the old one's place (`replaces` only comes if she had already answered).
      // In a class her bubble is markdown (a code block, a list, a link), never HTML.
      if (ev.replaces && state.lastPartnerNode) {
        if (state.mode === "class") state.lastPartnerNode.replaceChildren(...renderMarkdown(ev.text));
        else state.lastPartnerNode.textContent = ev.text;
        followChat(state.lastPartnerNode); // in a class, the new reply may be taller: it is kept whole in view
      } else {
        // Her first line of the session (the greeting) leaves a class at the panel's title; every later one is followed.
        state.lastPartnerNode = addMessage("partner", state.mode === "class" ? renderMarkdown(ev.text) : ev.text,
          { follow: state.lastPartnerNode !== null });
      }
      companionReply(ev);
      break;
    case "story":
      renderStoryHelp(ev);
      showHelp(ev.help === "full" || ev.help === "cues"); // without help, folded: only "Show the key points" is in it
      showSessionTopic(ev.title);
      break;
    case "class":
      // Before `session`: the class panel, at the section he was in (on narrow screens in the help panel, open).
      renderClassBox(ev);
      showHelp(true);
      showSessionTopic(ev.title);
      break;
    case "reply_audio":
      stopNarration(); // her reply: she stops reading the class
      if (ev.audio_b64) playAudio(ev.audio_b64, ev.mime, ev.visemes);
      else forgetLastAudio(); // a class's reply may come without a voice: there is nothing of it to replay
      setBusy(false);
      break;
    case "transcript":
      onTranscript(ev);
      break;
    case "transcript_corrected":
      onTranscriptCorrected(ev);
      break;
    case "feedback":
      renderFeedback(ev);
      break;
    case "progress":
      if (ev.answered < state.answered) onRepeatRequest();
      else if (ev.answered > state.answered && state.transcripts.get(state.lastTurnId)?.corrected) onRepeatUndone();
      state.answered = ev.answered;
      showProgress(ev.answered, ev.total);
      break;
    case "report_pending":
      finishPractice();
      $("report-box").replaceChildren(pendingCard(t("session.report_pending")));
      setStatus(t("session.report_pending"));
      break;
    case "report":
      renderReport(ev);
      revealFeedback();
      showInPanel($("report-box"));
      showSummary();
      finishPractice();
      state.reportReceived = true;
      addMessage("system", t("session.interview_over"));
      break;
    case "lesson_result_pending":
      finishPractice();
      $("report-box").replaceChildren(pendingCard(t("session.lesson_result_pending")));
      setStatus(t("session.lesson_result_pending"));
      break;
    case "lesson_result":
      renderLessonResult(ev);
      showInPanel($("report-box"));
      showSummary();
      finishPractice();
      state.reportReceived = true;
      addMessage("system", t("session.lesson_over"));
      break;
    case "story_result_pending":
      finishPractice();
      $("report-box").replaceChildren(pendingCard(t("session.story_result_pending")));
      setStatus(t("session.story_result_pending"));
      break;
    case "story_result":
      renderStoryResult(ev);
      showInPanel($("report-box"));
      showSummary();
      finishPractice();
      state.reportReceived = true;
      addMessage("system", t("session.round_over"));
      break;
    case "practice_words":
      // Arrives once at the end, after the report or the result (alone in a conversation). Without words nothing is
      // painted.
      revealFeedback(); // in immersion, the cards show at the end even if the report did not arrive
      if (!Array.isArray(ev.words) || ev.words.length === 0) break;
      renderPracticeWords(ev);
      showSummary();
      state.reportReceived = true; // there is something to review: `ended` leaves the screen with "Back to start"
      if (state.mode === "conversation") addMessage("system", t("session.conversation_over"));
      break;
    case "no_speech":
      addMessage("system", t("session.no_speech"));
      setBusy(false);
      companionIdle(state.mode);
      break;
    case "error":
      if (state.correcting && !state.correcting.accepted) rejectCorrection(); // the server refused the correction
      addMessage("system error", ev.message);
      companionIdle(state.mode);
      $("report-box").querySelector(".pending")?.remove(); // the report or the result is no longer coming
      if (state.ending && state.reportReceived) {
        // After End, "Practice your words" shows even if the report fails (before this error). If closing fails too,
        // `ended` does not arrive: the final screen with the list and "Back to start" shows now.
        state.ending = false;
        showEnded();
        break;
      }
      if (state.ending) {
        // `ended` was expected after End: if the server fails, do not leave the screen hanging.
        state.ending = false;
        backToSetup();
        $("warnings").textContent = ev.message;
        break;
      }
      if (!state.sessionOpen) {
        // `start` rejected (also when the lesson could not be prepared): do not leave a dead practice screen.
        backToSetup();
        $("warnings").textContent = ev.message;
        break;
      }
      setBusy(false);
      break;
    case "ended":
      state.sessionOpen = false;
      if (state.ending) {
        state.ending = false;
        if (state.reportReceived) showEnded();
        else backToSetup(); // without answers there is no report or result: back to the start screen
      } else {
        setStatus(t("session.status_ended"));
      }
      break;
  }
}

function finishPractice() {
  state.finished = true;
  abortTalk(); // an answer after the last one, or after End, is not sent
  stopNarration(); // End in a class: she stops reading it
  stopAppPoll(); // and the panel stops asking about the learner's app
  closeCorrections(); // e.g. the feedback of the last answer arrived before the session closed
  state.retryNext = false;
  $("retry-hint").classList.add("hidden");
  $("retry-btn").disabled = true;
  mic.setDisabled(true);
  refreshAsk();
  setStatus(finishedLabel());
}

function showEnded() {
  state.sessionEnded = true;
  setEndDisabled(false);
  setEndLabel(t("session.back_to_start"));
  setStatus(finishedLabel());
}

function isTyping(e) {
  return e.target instanceof HTMLInputElement || e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLSelectElement;
}

// A focused button (or a summary that opens a part) of the boxes beside the chat is pressed with the space bar: "Practice
// your words", a feedback card (the "Correct what I said" editor and its lines of changes), the lesson's card, the
// story's help and the class panel, wherever they are; on narrow screens also the sheet's, the help panel's and the
// summary switch's. Not the session's controls nor the turns' tags: after pressing Retry (or talking with the mouse),
// the space bar is still for talking.
const PRACTICE_AREAS = ["report-box", "pron-train", "feedback-list", "feedback-column", "story-box", "lesson-box",
  "class-box", "questions-bar", "feedback-sheet", "help-panel", "view-switch"];

function isPracticeButton(e) {
  const pressable = e.target instanceof HTMLButtonElement || e.target?.tagName === "SUMMARY";
  return pressable && PRACTICE_AREAS.some((id) => $(id).contains(e.target));
}

function resetPractice() {
  $("log").replaceChildren();
  $("feedback-list").replaceChildren();
  $("report-box").replaceChildren();
  $("lesson-box").replaceChildren();
  $("story-box").replaceChildren();
  resetClass(); // empties the class panel and stops its voice
  state.cards.clear();
  state.transcripts.clear();
  state.youNodes.clear();
  state.summaryTags.clear();
  state.marks.clear();
  state.whisperWords.clear();
  state.lastTurnId = null;
  state.lastTurnPrompt = "";
  state.lastPartnerNode = null;
  state.correcting = null;
  $("retry-btn").disabled = true;
  state.retryNext = false;
  $("retry-hint").classList.add("hidden");
  state.retryPrompt = "";
  state.previousRetryPrompt = "";
  state.answered = 0;
  state.lastPartnerLine = "";
  state.lastAudio?.pause();
  state.lastAudio = null;
  state.exampleAudio?.pause();
  state.exampleAudio = null;
  stopPracticeAudio();
  $("replay-btn").disabled = true;
  state.finished = false;
  state.reportReceived = false;
  state.ending = false;
  state.sessionEnded = false;
  setEndDisabled(false);
  setEndLabel(t("shell.end"));
  $("progress").classList.add("hidden");
  $("immersion-note").classList.add("hidden");
  resetLayout(); // with its boxes empty: no sheet, no help panel, no summary
}

export async function startSession(startMessage, mode, immersion, total) {
  cancelGreeting(); // before waiting for the microphone: if "Start" was the first click, the greeting no longer plays
  $("warnings").textContent = "";
  try {
    await ensureMic(); // asking for permission here keeps the first turn from getting stuck recording
    if (!state.ws) await connect();
  } catch (err) {
    $("warnings").textContent = err.message;
    return;
  }
  resetPractice();
  state.orphanEnded = false;
  state.mode = mode;
  $("practice").dataset.mode = mode; // a class's log follows the chat in the middle (shell.js's LOG)
  state.immersion = immersion;
  $("ask-row").classList.toggle("hidden", mode !== "class");
  $("questions-bar").classList.toggle("hidden", mode !== "class");
  $("ask-input").value = "";
  state.topic = sessionTopic(startMessage);
  $("session-mode").textContent = modeLabel(mode);
  showSessionTopic(state.topic); // the lesson's and the story's titles come with their first event
  if (mode === "interview") {
    $("progress").textContent = t("session.progress", { current: 1, total });
    $("progress").classList.remove("hidden");
  }
  if (immersion) $("immersion-note").classList.remove("hidden");
  $("setup").classList.add("hidden");
  $("practice").classList.remove("hidden");
  setNavEnabled(false); // the session is left with End: the menu stays off until then
  setBusy(true);
  companionIdle(mode);
  state.ws.send(JSON.stringify(startMessage));
}

// Topic of the practice sentences: the conversation's. In the interview and the lesson, "": the role is already in the
// prompt, and the lesson would steer the sentences towards the technique instead of the user's work.
function sessionTopic(message) {
  return message.mode === "conversation" ? (message.topic || "").trim() : "";
}

// Every way off the practice screen goes through here (End, Back to start, `ended` or an error while it ends, a
// rejected `start`).
function backToSetup() {
  abortTalk(); // e.g. the space bar still held: nothing goes on recording behind the start screen
  stopNarration(); // nor does the class go on being read behind it
  stopAppPoll();
  state.lastAudio?.pause();
  state.exampleAudio?.pause();
  stopPracticeAudio();
  cancelPracticeRecording();
  // A tag tapped while the session was ending may have opened the sheet: it would keep the page from scrolling and
  // hold Tab behind the start screen.
  closeFeedbackSheet();
  // The header shows the connection's state again, as the start screen does at load: "Disconnected" without a socket,
  // nothing while it is open (there is no "connected" text).
  setStatus(state.ws ? "" : t("shell.disconnected"));
  $("practice").classList.add("hidden");
  $("setup").classList.remove("hidden");
  setNavEnabled(true);
  companionIdle("setup");
  onSetup();
}

// Puts the microphone between Retry and Replay audio and registers the keyboard and the session buttons. `onSetup()`
// runs when the user is back on the start screen, `cancelGreeting()` silences the start-up greeting when a session
// starts and `setNavEnabled(enabled)` turns the menu off while the session is on screen and on again when it is left.
export function initSession(callbacks) {
  ({ onSetup, cancelGreeting, setNavEnabled } = callbacks);
  mic = micButton({ id: "talk-btn", onEvent: talk });
  $("retry-btn").after(mic.node);
  initChat({ closeCorrections, showInPanel, issueTitle, setTalkDisabled: mic.setDisabled });
  initLayout({ onSheetOpen: abortTalk, onQuestionsCollapse: abortTalk });

  // The space bar holds to talk (a press without a position: dragging cannot cancel it) and Escape cancels a hold.
  // With the feedback sheet open it is left to the sheet (it presses a button, or scrolls).
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && gesture.phase !== "idle") {
      e.preventDefault();
      talk({ type: "escape" });
      return;
    }
    if (e.code !== "Space" || e.repeat || isTyping(e) || isPracticeButton(e) || !practicing()
      || feedbackSheetOpen() || questionsCollapsed()) return;
    e.preventDefault();
    talk({ type: "press" });
  });

  document.addEventListener("keyup", (e) => {
    if (e.code !== "Space" || isTyping(e) || isPracticeButton(e) || !practicing()) return;
    e.preventDefault();
    talk({ type: "release" });
  });

  $("retry-btn").addEventListener("click", () => {
    state.retryNext = true;
    const hint = $("retry-hint");
    hint.textContent = t("session.retry_hint", { prompt: state.retryPrompt });
    hint.classList.remove("hidden");
  });

  $("replay-btn").addEventListener("click", () => {
    if (!state.lastAudio) return;
    stopPracticeAudio();
    state.lastAudio.currentTime = 0;
    companionSpeak(state.lastAudio, state.lastVisemes);
    state.lastAudio.play().catch(() => {});
  });

  $("ask-send").addEventListener("click", sendAsk);
  $("ask-input").addEventListener("input", refreshAsk);
  $("ask-input").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || e.shiftKey || e.isComposing) return; // Shift+Enter is a new line
    e.preventDefault();
    sendAsk();
  });

  $("end-btn").addEventListener("click", endSession);
  $("session-back").addEventListener("click", endSession);
}

// A doubt typed in a class: her voice stops, his words show as a bubble (no feedback tag) and she answers. The spoken
// turn before it is no longer the last one (the server would refuse to correct it, since her last exchange is now the
// doubt's): its "Correct what I said" goes, and a feedback of it that arrives later comes without one.
function sendAsk() {
  const text = $("ask-input").value.trim();
  if (!text || $("ask-send").disabled || !state.ws) return;
  stopNarration();
  state.lastTurnId = null;
  closeCorrections();
  addMessage("you", text);
  setBusy(true);
  companionThinking();
  state.ws.send(JSON.stringify({ type: "ask", text }));
  $("ask-input").value = "";
  refreshAsk();
}

// "End" (and the back arrow of narrow screens).
function endSession() {
  if (state.sessionEnded) {
    backToSetup(); // the report or the result is here and the session closed: "Back to start"
    return;
  }
  const waitForResult = state.sessionOpen && state.ws !== null && !state.reportReceived;
  if (state.ws && state.sessionOpen) {
    state.orphanEnded = true; // late events of this session must not send a second `end`
    state.ws.send(JSON.stringify({ type: "end" }));
  }
  if (waitForResult) {
    // Ending halfway: the server builds the report or the result from what was answered (in an interview or a
    // lesson) and "Practice your words", and then sends `ended`.
    state.ending = true;
    finishPractice();
    setEndDisabled(true);
    setStatus(endingLabel());
    return;
  }
  backToSetup();
}
