// The companion's face: the current expression (the blends of avatar.yaml), blinking, the lips and the tip of the
// tongue of the faces with `tongue`. The lips follow Kokoro's viseme line if it comes with the audio; otherwise, the
// audio's volume (Web Audio).
import { createTongue } from "./tongue.js";

const VISEMES = ["aa", "ih", "ou", "ee", "oh"];
const LIP_WEIGHT = 0.75;
const VOLUME_FLOOR = 0.02; // below it, mouth closed
const VOLUME_GAIN = 8;
const BLINK_EVERY_S = [2, 6];
const DOUBLE_BLINK = 0.1;
const BLINK_S = 0.12;
const SPEAKING_FACE = 0.6; // while she speaks, the expression is toned down so the lips can be read
const FACE_RATE = 8; // smoothing of the expression (1/s)
const LIP_RATE = 22; // the lips, faster
const VOICE_WAIT_S = 10; // a reply's face waits for its voice at most this long (Kokoro may take a while)
const TONGUE_RATE = 14; // the tongue comes out and hides a little faster than the face

const random = (min, max) => min + Math.random() * (max - min);
const approach = (current, target, rate, dt) => current + (target - current) * (1 - Math.exp(-rate * dt));

// A single AudioContext to measure the volume. It is created and resumed with the user's first gesture: connecting an
// audio to a suspended context would mute it, so it is only connected once the context is running.
let audioContext = null;
const analysers = new WeakMap(); // an <audio> can only be connected once
function wakeAudio() {
  try {
    audioContext ??= new AudioContext();
    if (audioContext.state === "suspended") audioContext.resume().catch(() => {});
  } catch {
    audioContext = null;
  }
}
document.addEventListener("pointerdown", wakeAudio);
document.addEventListener("keydown", wakeAudio);

function analyserFor(audio) {
  if (analysers.has(audio)) return analysers.get(audio);
  if (!audioContext || audioContext.state !== "running") return null;
  try {
    const source = audioContext.createMediaElementSource(audio);
    const analyser = audioContext.createAnalyser();
    analyser.fftSize = 1024;
    source.connect(analyser);
    analyser.connect(audioContext.destination);
    const entry = { analyser, data: new Float32Array(analyser.fftSize) };
    analysers.set(audio, entry);
    return entry;
  } catch {
    return null;
  }
}

function volume(entry) {
  entry.analyser.getFloatTimeDomainData(entry.data);
  let sum = 0;
  for (const value of entry.data) sum += value * value;
  return Math.sqrt(sum / entry.data.length);
}

export function createFace(avatar, config) {
  const { vrm } = avatar;
  const manager = vrm.expressionManager;
  const faces = config.faces || {};
  const neutral = { expressions: {}, morphs: {}, eyes_closed: false, tongue: false, while_speaking: null };
  const expressionNames = [...new Set(Object.values(faces).flatMap((face) => Object.keys(face.expressions || {})))];
  const morphNames = [...new Set(Object.values(faces).flatMap((face) => Object.keys(face.morphs || {})))];
  const warned = new Set();
  const warnOnce = (name, what) => {
    if (warned.has(name)) return;
    warned.add(name);
    console.warn(`The companion's model has no ${what} "${name}": it is ignored.`);
  };

  // Morph targets by suffix (Fcl_EYE_Joy): the provisional VRM calls them "Face.M_F00_000_00_Fcl_EYE_Joy".
  const morphTargets = new Map();
  vrm.scene.traverse((object) => {
    const dictionary = object.morphTargetDictionary;
    if (!dictionary || !object.morphTargetInfluences) return;
    for (const suffix of morphNames) {
      for (const [key, index] of Object.entries(dictionary)) {
        if (key.endsWith(suffix)) {
          if (!morphTargets.has(suffix)) morphTargets.set(suffix, []);
          morphTargets.get(suffix).push({ mesh: object, index });
        }
      }
    }
  });
  for (const suffix of morphNames) if (!morphTargets.has(suffix)) warnOnce(suffix, "morph target");
  const usableExpressions = expressionNames.filter((name) => {
    if (manager?.getExpression(name)) return true;
    warnOnce(name, "expression");
    return false;
  });
  // The faces' expressions never block the mouth: VRoid's VRM 1.0 models may set overrideMouth "block" on the emotions,
  // and then the lips would stay still while she speaks with that face.
  for (const name of usableExpressions) manager.getExpression(name).overrideMouth = "none";
  // Without VRoid's mouth (or if anything fails), the companion goes on as before, without a tongue.
  let tongue = null;
  if (Object.values(faces).some((face) => face.tongue)) {
    try {
      tongue = createTongue(vrm);
    } catch (err) {
      console.warn("The companion's tongue could not be set up; she goes on without it.", err);
    }
  }

  const current = { expressions: {}, morphs: {}, lips: {} };
  let time = 0;
  let base = "neutral";
  let shown = null;
  let shownUntil = 0;
  let waitingVoiceUntil = 0; // a reply's face is kept until its voice starts (or VOICE_WAIT_S passes)
  let speaking = null; // { audio, visemes }
  let wasLive = false;
  let nextBlink = random(...BLINK_EVERY_S);
  let blinkStart = -1;
  let doubleBlink = false;
  let tongueOut = 0;

  const live = () => Boolean(speaking && !speaking.audio.paused && !speaking.audio.ended);

  function lipTargets() {
    const targets = {};
    if (!live()) return targets;
    const { audio, visemes } = speaking;
    if (visemes) {
      const now = audio.currentTime;
      const segment = visemes.find(([start, end]) => start <= now && now < end);
      if (segment && segment[2] !== "sil") targets[segment[2]] = LIP_WEIGHT;
      return targets;
    }
    const entry = analyserFor(audio);
    if (entry) targets.aa = Math.min(0.8, Math.max(0, (volume(entry) - VOLUME_FLOOR) * VOLUME_GAIN));
    return targets;
  }

  function blinkValue(dt, eyesClosed) {
    if (eyesClosed) {
      blinkStart = -1;
      return 0;
    }
    if (blinkStart < 0 && (nextBlink -= dt) <= 0) {
      blinkStart = time;
      doubleBlink = Math.random() < DOUBLE_BLINK;
      nextBlink = random(...BLINK_EVERY_S);
    }
    if (blinkStart < 0) return 0;
    const phase = (time - blinkStart) / BLINK_S;
    if (phase >= 1) {
      blinkStart = doubleBlink ? time + 0.08 : -1; // the second blink, after a short pause
      doubleBlink = false;
      return 0;
    }
    return phase < 0 ? 0 : 1 - Math.abs(phase * 2 - 1);
  }

  avatar.onUpdate((dt) => {
    time += dt;
    // The morph targets the face writes go back to zero before vrm.update: if an expression also uses one, the manager
    // writes it again, and if not, without this it would keep the previous frame's value.
    for (const targets of morphTargets.values()) {
      for (const { mesh, index } of targets) mesh.morphTargetInfluences[index] = 0;
    }
    const isLive = live();
    if (isLive) waitingVoiceUntil = 0; // she is speaking: the face stays while it plays and `holdMs` after
    if (wasLive && !isLive) shownUntil = time + (speaking?.holdMs ?? 2000) / 1000; // silent: hold the face, then back
    wasLive = isLive;
    const talking = isLive || time < waitingVoiceUntil;
    const keep = talking || time < shownUntil;
    const faceId = shown && keep ? shown : base;
    if (!keep) shown = null;
    // While she speaks (or waits for her voice), the `while_speaking` face if it has one: its own shows when she stops.
    const chosen = faces[faceId] || faces.neutral || neutral;
    const face = (talking && faces[chosen.while_speaking]) || chosen;
    const scale = isLive ? SPEAKING_FACE : 1;
    for (const name of usableExpressions) {
      const target = (face.expressions?.[name] || 0) * scale;
      current.expressions[name] = approach(current.expressions[name] || 0, target, FACE_RATE, dt);
      manager.setValue(name, current.expressions[name]);
    }
    for (const name of morphNames) {
      current.morphs[name] = approach(current.morphs[name] || 0, (face.morphs?.[name] || 0) * scale, FACE_RATE, dt);
    }
    const lips = lipTargets();
    for (const name of VISEMES) {
      current.lips[name] = approach(current.lips[name] || 0, lips[name] || 0, LIP_RATE, dt);
      manager?.setValue(name, current.lips[name]);
    }
    manager?.setValue("blink", blinkValue(dt, Boolean(face.eyes_closed)));
    // The tongue only with the mouth still: while she speaks (or waits for her voice) it hides.
    const tongueTarget = face.tongue && !talking ? 1 : 0;
    tongueOut = approach(tongueOut, tongueTarget, TONGUE_RATE, dt);
  });

  // The loose morph targets go after vrm.update: otherwise the expression manager would overwrite them.
  avatar.onAfterUpdate(() => {
    for (const [name, targets] of morphTargets) {
      const value = current.morphs[name] || 0;
      for (const { mesh, index } of targets) {
        mesh.morphTargetInfluences[index] = Math.max(mesh.morphTargetInfluences[index], value);
      }
    }
    tongue?.update(tongueOut); // after the morph targets: it follows the lip as it ends up in this frame
  });

  return {
    setBase(faceId) {
      base = faces[faceId] ? faceId : "neutral";
    },
    show(faceId, holdMs = 2000) {
      shown = faces[faceId] ? faceId : null;
      shownUntil = time + holdMs / 1000;
      waitingVoiceUntil = time + VOICE_WAIT_S;
    },
    // Drops the face being shown (the greeting's) so it goes back to the resting one.
    clearShown() {
      shown = null;
      shownUntil = 0;
      waitingVoiceUntil = 0;
    },
    speak(audio, visemes, holdMs = 2000) {
      speaking = { audio, visemes: Array.isArray(visemes) && visemes.length ? visemes : null, holdMs };
      if (shown) shownUntil = time + holdMs / 1000;
    },
    stopSpeaking() {
      speaking = null;
    },
    isSpeaking: live,
  };
}
