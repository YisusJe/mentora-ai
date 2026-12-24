// The companion's motion. Three pieces:
// - the base pose (relaxed arms, never a T-pose), restored every frame;
// - the idle and gesture clips (optional: animations/ in the character pack), with an AnimationMixer;
// - on top, small procedural rotations: breathing, swaying, a lively head and the pose of each state.
// The gaze follows the camera, with an occasional quick glance elsewhere.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMAnimationLoaderPlugin, createVRMAnimationClip } from "@pixiv/three-vrm-animation";
import { loadMixamoAnimation } from "../vendor/mixamo/loadMixamoAnimation.js";

// Arms: angle (rad) of the arm down from the T-pose and of the elbow forward. If the arms look wrong on screen, they
// are adjusted here.
const ARM_DOWN = 1.2;
const ELBOW_BEND = 0.25;
const FADE_S = 0.3;
const IDLE_SWITCH_S = [10, 20]; // switches idle clip every 10-20 s
const GLANCE_EVERY_S = [4, 9];
const GLANCE_S = [0.4, 0.8];
const THINK_DELAY_S = 1;
const NOD_EVERY_S = 3;
const OFFSET_BONES = ["spine", "chest", "neck", "head"];

const random = (min, max) => min + Math.random() * (max - min);

function loadClip(url, vrm) {
  if (url.toLowerCase().endsWith(".vrma")) {
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMAnimationLoaderPlugin(parser));
    return loader.loadAsync(url).then((gltf) => createVRMAnimationClip(gltf.userData.vrmAnimations[0], vrm));
  }
  return loadMixamoAnimation(url, vrm);
}

export function createMotion(avatar, config) {
  const { vrm, camera } = avatar;
  // In VRM 0.x models the normalized space is turned 180° around Y: rotations around X and Z change sign.
  const s = vrm.meta?.metaVersion === "0" ? -1 : 1;
  const bone = (name) => vrm.humanoid.getNormalizedBoneNode(name);
  const arms = {
    leftUpperArm: new THREE.Euler(0, 0, -ARM_DOWN * s),
    rightUpperArm: new THREE.Euler(0, 0, ARM_DOWN * s),
    leftLowerArm: new THREE.Euler(0, -ELBOW_BEND, 0),
    rightLowerArm: new THREE.Euler(0, ELBOW_BEND, 0),
  };

  // The gaze: an object that follows the camera with an offset.
  const gaze = new THREE.Object3D();
  avatar.scene.add(gaze);
  if (vrm.lookAt) vrm.lookAt.target = gaze;
  const glance = new THREE.Vector3();
  let nextGlance = random(...GLANCE_EVERY_S);
  let glanceEnd = 0;

  const mixer = new THREE.AnimationMixer(vrm.scene);
  const idles = [];
  const moves = new Map();
  let idleAction = null;
  let nextIdleSwitch = random(...IDLE_SWITCH_S);
  let gestureAction = null;

  let state = "idle";
  let stateSince = 0;
  let time = 0;
  let thinkingMovePlayed = false;

  const playIdle = (action) => {
    if (!action || action === idleAction) return;
    action.reset().fadeIn(FADE_S).play();
    idleAction?.fadeOut(FADE_S);
    idleAction = action;
  };

  // Clips in the background: the companion already moves while they load, and one that fails is just skipped.
  for (const url of config.idles || []) {
    loadClip(url, vrm)
      .then((clip) => {
        const action = mixer.clipAction(clip);
        action.setLoop(THREE.LoopRepeat, Infinity);
        idles.push(action);
        if (!idleAction && !gestureAction) playIdle(action);
      })
      .catch((err) => console.warn(`The idle clip ${url} could not be loaded`, err));
  }
  for (const [id, url] of Object.entries(config.moves || {})) {
    loadClip(url, vrm)
      .then((clip) => {
        const action = mixer.clipAction(clip);
        action.setLoop(THREE.LoopOnce, 1);
        moves.set(id, action);
      })
      .catch((err) => console.warn(`The gesture ${id} (${url}) could not be loaded`, err));
  }

  // Ends the gesture with a fade towards idle (the clip holds its last frame while it fades).
  function endGesture() {
    if (!gestureAction) return;
    gestureAction.fadeOut(FADE_S);
    gestureAction = null;
    const idle = idleAction;
    idleAction = null;
    playIdle(idle || idles[0]);
  }

  mixer.addEventListener("finished", (event) => {
    if (event.action === gestureAction) endGesture();
  });

  function playMove(id) {
    const action = moves.get(id);
    if (!action) return; // without its clip, the gesture does not exist
    gestureAction?.fadeOut(FADE_S);
    action.clampWhenFinished = true; // without this, it switches off abruptly at the end and the pose jumps
    action.reset().fadeIn(FADE_S).play();
    idleAction?.fadeOut(FADE_S);
    gestureAction = action;
  }

  function setState(next) {
    if (next === state) return;
    if (state === "thinking" && gestureAction && gestureAction === moves.get("think")) endGesture(); // done thinking
    state = next;
    stateSince = 0;
    thinkingMovePlayed = false;
  }

  // Base pose: the bones the procedural rotations touch go back to rest and the arms down. If a clip is playing, the
  // mixer overwrites it afterwards.
  function resetBase() {
    for (const name of OFFSET_BONES) bone(name)?.quaternion.identity();
    for (const [name, euler] of Object.entries(arms)) bone(name)?.rotation.copy(euler);
  }

  const offset = new THREE.Quaternion();
  const euler = new THREE.Euler();
  function addRotation(name, x, y, z) {
    const node = bone(name);
    if (!node) return;
    offset.setFromEuler(euler.set(x * s, y, z * s));
    node.quaternion.multiply(offset);
  }

  function updateGaze(dt) {
    nextGlance -= dt;
    if (state === "thinking" && stateSince > THINK_DELAY_S) {
      glance.set(0.35, 0.3, 0); // up and to one side
    } else if (time < glanceEnd) {
      // the quick glance goes on
    } else if (nextGlance <= 0) {
      glance.set(random(-0.35, 0.35), random(-0.15, 0.2), 0);
      glanceEnd = time + random(...GLANCE_S);
      nextGlance = random(...GLANCE_EVERY_S);
    } else {
      glance.set(0, 0, 0);
    }
    gaze.position.copy(camera.position).add(glance);
  }

  avatar.onUpdate((dt) => {
    time += dt;
    stateSince += dt;
    resetBase();
    if (idles.length > 1 && !gestureAction && (nextIdleSwitch -= dt) <= 0) {
      const others = idles.filter((action) => action !== idleAction);
      playIdle(others[Math.floor(Math.random() * others.length)]);
      nextIdleSwitch = random(...IDLE_SWITCH_S);
    }
    mixer.update(dt);

    const lively = state === "speaking" ? 1.6 : 1;
    const breath = Math.sin(time * Math.PI * 2 * 0.25);
    addRotation("chest", 0.02 * breath, 0, 0);
    addRotation("spine", 0.008 * breath, 0.02 * Math.sin(time * 0.4), 0.015 * Math.sin(time * 0.6));
    addRotation("head",
      lively * 0.02 * Math.sin(time * 0.9 + 1.3),
      lively * 0.03 * Math.sin(time * 0.53),
      lively * 0.015 * Math.sin(time * 0.71 + 0.4));
    if (state === "listening") {
      const nod = Math.max(0, Math.sin((stateSince % NOD_EVERY_S) / NOD_EVERY_S * Math.PI * 2)) ** 3;
      addRotation("head", 0.06 * nod, 0, 0.08);
    } else if (state === "thinking" && stateSince > THINK_DELAY_S) {
      addRotation("head", -0.05, 0.06, -0.07);
      if (!thinkingMovePlayed) {
        thinkingMovePlayed = true;
        playMove("think");
      }
    }
    updateGaze(dt);
  });

  return { setState, playMove, getState: () => state };
}
