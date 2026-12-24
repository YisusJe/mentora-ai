// Joins the app with the companion's avatar. It never breaks the app: without a model, without WebGL or if anything
// fails to load, neither her column (wide) nor her strip (medium and narrow) appears and the content stays centred.
// The state functions do nothing while there is no avatar.
import { t } from "../i18n.js";
import { awayLine, standingLine } from "./standing.js";
import { affectionBar } from "../components/level-bar.js";

let avatar = null;
let motion = null;
let face = null;
let loadToken = 0;
let moodFace = "neutral"; // the resting face of her mood; kept even while the avatar is not there yet
let greetingFace = null; // the face of the greeting, waiting to be shown once there is a face
let currentMode = "setup";
let affection = null; // the affection bar under the standing; built the first time the standing arrives

let webglSupport = null;

function webglAvailable() {
  if (webglSupport !== null) return webglSupport;
  try {
    const probe = document.createElement("canvas");
    const ctx = probe.getContext("webgl2") || probe.getContext("webgl");
    ctx?.getExtension?.("WEBGL_lose_context")?.loseContext?.();
    webglSupport = Boolean(ctx);
  } catch {
    webglSupport = false;
  }
  return webglSupport;
}

const $ = (id) => document.getElementById(id);

function hidePane() {
  document.getElementById("companion-pane").classList.add("hidden");
  document.body.classList.remove("has-companion");
}

// Returns true if the companion is on screen and false if not (no model, no WebGL or it failed to load).
export async function initCompanion() {
  const token = ++loadToken;
  avatar?.dispose();
  avatar = motion = face = null;
  try {
    const response = await fetch("/api/avatar/config");
    if (token !== loadToken) return false;
    if (!response.ok) throw new Error(`/api/avatar/config answered ${response.status}`);
    const config = await response.json();
    if (token !== loadToken) return false;
    if (config.error) console.warn(`${config.error} The companion stays neutral, without gestures.`);
    if (!config.model || !webglAvailable()) {
      hidePane();
      return false;
    }
    // The pane is shown before the scene is created: so the canvas already has a size.
    document.getElementById("companion-pane").classList.remove("hidden");
    document.body.classList.add("has-companion");
    const [{ createAvatar }, { createMotion }, { createFace }] = await Promise.all([
      import("../avatar/avatar.js"), import("../avatar/motion.js"), import("../avatar/face.js"),
    ]);
    if (token !== loadToken) return false;
    const created = await createAvatar(
      document.getElementById("companion-canvas"),
      config,
      { isCancelled: () => token !== loadToken },
    );
    if (!created || token !== loadToken) {
      created?.dispose();
      return false;
    }
    avatar = created;
    motion = createMotion(avatar, config);
    face = createFace(avatar, config);
    applyIdle();
    if (greetingFace) showGreetingFace();
    // While her voice plays, the body speaks; when it stops it goes back to rest (unless it is listening or thinking).
    let talking = false;
    avatar.onUpdate(() => {
      const now = face.isSpeaking();
      if (now === talking) return;
      talking = now;
      if (now) motion.setState("speaking");
      else if (motion.getState() === "speaking") motion.setState("idle");
    });
    return true;
  } catch (err) {
    if (token !== loadToken) return false;
    console.warn("The companion could not be loaded; the app goes on without her.", err);
    avatar?.dispose();
    avatar = motion = face = null;
    hidePane();
    return false;
  }
}

// The companion's standing (GET /api/companion). Never throws: returns the data or null.
export async function loadStanding() {
  try {
    const response = await fetch("/api/companion");
    if (!response.ok) throw new Error(`/api/companion answered ${response.status}`);
    return await response.json();
  } catch (err) {
    console.warn("The companion's standing could not be loaded.", err);
    return null;
  }
}

function applyIdle() {
  motion?.setState("idle");
  face?.setBase(currentMode === "setup" || currentMode === "conversation" ? moodFace : "neutral");
}

// The resting face of "setup" and "conversation" (the one of her mood).
export function companionMood(faceId) {
  moodFace = faceId || "neutral";
  applyIdle();
}

// mode: "setup" | "conversation" | "interview" | "lesson" | "story". Her mood only shows on the start screen and in the
// conversation.
export function companionIdle(mode) {
  // On leaving the start screen, the greeting's face is not carried into the interview (only in that transition: the
  // face of a reply has to keep working).
  if (currentMode === "setup" && mode !== "setup") {
    greetingFace = null;
    face?.clearShown();
  }
  currentMode = mode;
  $("companion-standing")?.classList.toggle("hidden", mode !== "setup");
  applyIdle();
}

function showGreetingFace() {
  // Without a voice, the face lasts as long as show waits for one (about 10 s) and goes back to the mood's.
  if (greetingFace && currentMode === "setup") face?.show(greetingFace, 6000);
  greetingFace = null;
}

// Only the standing (streak, days away and resting face), without touching the bubble or the greeting's face: so it
// does not overwrite the reaction to an attempt. A late answer of /api/companion never changes anything off the start
// screen.
export function companionStatus(data) {
  if (currentMode !== "setup") return;
  if (data.error) console.warn(data.error);
  $("companion-canvas")?.setAttribute("aria-label",
    (typeof data.name === "string" && data.name.trim()) ? data.name : t("shell.companion_label"));
  $("companion-standing")?.classList.remove("hidden");
  $("companion-status").textContent = standingLine(data, t);
  if (!affection) {
    affection = affectionBar();
    $("companion-status").after(affection.node);
  }
  affection.set(data);
  $("companion-away").textContent = awayLine(data, t);
  moodFace = data.mood?.face || "neutral";
  applyIdle();
}

// Paints the standing and the greeting under the companion (plain DOM, even while the avatar loads) and sets the
// greeting's face.
export function companionGreet(data) {
  if (currentMode !== "setup") return;
  companionStatus(data);
  $("companion-bubble").textContent = data.greeting?.text ?? "";
  greetingFace = data.greeting?.face ?? null;
  showGreetingFace();
}

export function companionListening() {
  motion?.setState("listening");
}

export function companionThinking() {
  motion?.setState("thinking");
}

export function companionReply({ face: faceId, move }) {
  motion?.setState("idle"); // she has answered: no longer thinking (she speaks once her voice plays)
  if (faceId) face?.show(faceId);
  if (move) motion?.playMove(move);
}

// audio: HTMLAudioElement; visemes: [[start, end, viseme], …] or null (the mouth follows the volume)
export function companionSpeak(audio, visemes) {
  face?.speak(audio, visemes);
}
