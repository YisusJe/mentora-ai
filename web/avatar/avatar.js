// The companion's scene: loads the VRM, frames it from the waist to the head (only her head on a short canvas: shot.js)
// and draws it in a loop that pauses while the browser tab is hidden. The motion (motion.js) and the face (face.js)
// hook into onUpdate and onAfterUpdate.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";
import { shotFor } from "./shot.js";

const MODEL_URL = "/api/avatar/model";
const FOV = 30;
const MAX_PIXEL_RATIO = 1.5;

// Where the camera stands to show the band from `bottom` to `top` (m) with a little margin, aimed `lift` above its
// middle.
function view(bottom, top, lift = 0) {
  const centerY = (top + bottom) / 2 + lift;
  const distance = ((top - bottom) / 2) / Math.tan(THREE.MathUtils.degToRad(FOV / 2)) * 1.08;
  return { centerY, distance };
}

// The shots, measured once on the model at rest (so going back to one gives the same picture): "bust" from the hips
// to a little above the head, with the camera at upper-chest height; "face" closer, aimed at the head, from a little
// below the chin to a little above the head (the head bone is at the base of the skull).
function shotsOf(vrm) {
  vrm.scene.updateMatrixWorld(true);
  const head = new THREE.Vector3();
  const hips = new THREE.Vector3();
  vrm.humanoid.getNormalizedBoneNode("head").getWorldPosition(head);
  vrm.humanoid.getNormalizedBoneNode("hips").getWorldPosition(hips);
  return {
    bust: view(hips.y - 0.05, head.y + 0.18, 0.03),
    face: view(head.y - 0.08, head.y + 0.2),
  };
}

function aim(camera, { centerY, distance }) {
  camera.position.set(0, centerY, distance);
  camera.lookAt(0, centerY, 0);
}

// VRoid (and UniVRM) VRMs keep the names of the morph targets in each primitive (primitives[i].extras.targetNames) and
// three.js only reads them from the mesh: without this they stay "0", "1"… and the face would not find them.
export function nameMorphTargets(gltf) {
  const meshes = gltf.parser.json.meshes || [];
  gltf.scene.traverse((object) => {
    if (!object.morphTargetDictionary) return;
    const where = gltf.parser.associations.get(object);
    const mesh = where && meshes[where.meshes];
    const names = mesh?.extras?.targetNames || mesh?.primitives?.[where.primitives ?? 0]?.extras?.targetNames;
    if (!Array.isArray(names) || names.length !== Object.keys(object.morphTargetDictionary).length) return;
    object.morphTargetDictionary = Object.fromEntries(names.map((name, index) => [name, index]));
  });
}

export async function createAvatar(canvas, config, { isCancelled = () => false } = {}) {
  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  const modelUrl = config?.character_id ? `${MODEL_URL}?v=${encodeURIComponent(config.character_id)}` : MODEL_URL;
  const gltf = await loader.loadAsync(modelUrl);
  const vrm = gltf.userData.vrm;
  if (!vrm) throw new Error("the file is not a VRM");
  if (isCancelled()) {
    VRMUtils.deepDispose(vrm.scene);
    return null;
  }

  let renderer = null;
  let observer = null;
  let onVisibility = null;
  let frameId = 0;
  let disposed = false;
  try {
    nameMorphTargets(gltf); // before the utilities, which may rebuild the meshes
    VRMUtils.removeUnnecessaryVertices(gltf.scene);
    VRMUtils.combineSkeletons(gltf.scene);
    VRMUtils.rotateVRM0(vrm); // VRM 0.x models face the other way
    vrm.scene.traverse((object) => { object.frustumCulled = false; });

    renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, MAX_PIXEL_RATIO));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(FOV, 1, 0.1, 20);
    const light = new THREE.DirectionalLight(0xffffff, Math.PI);
    light.position.set(1, 1.5, 2);
    scene.add(light, new THREE.AmbientLight(0xffffff, 0.4 * Math.PI));
    scene.add(vrm.scene);
    const shots = shotsOf(vrm);
    let shot = null;

    // The camera follows the canvas's size, and takes the other shot when its height crosses the limit.
    const resize = () => {
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      if (!width || !height) return;
      renderer.setSize(width, height, false);
      camera.aspect = width / height;
      camera.updateProjectionMatrix();
      const next = shotFor(height);
      if (next === shot) return;
      shot = next;
      aim(camera, shots[shot]);
    };
    observer = new ResizeObserver(resize);
    observer.observe(canvas);
    resize();

    const updates = [];
    const afterUpdates = [];
    const clock = new THREE.Clock();
    const loop = () => {
      if (disposed) return;
      frameId = requestAnimationFrame(loop);
      if (document.hidden) return;
      const dt = Math.min(clock.getDelta(), 0.1);
      for (const fn of updates) fn(dt);
      vrm.update(dt);
      for (const fn of afterUpdates) fn(dt);
      renderer.render(scene, camera);
    };
    onVisibility = () => { if (!document.hidden) clock.getDelta(); }; // on return, without a jump in time
    document.addEventListener("visibilitychange", onVisibility);
    loop();

    return {
      vrm,
      scene,
      camera,
      config,
      onUpdate: (fn) => updates.push(fn),
      onAfterUpdate: (fn) => afterUpdates.push(fn),
      dispose() {
        disposed = true;
        cancelAnimationFrame(frameId);
        observer.disconnect();
        document.removeEventListener("visibilitychange", onVisibility);
        VRMUtils.deepDispose(vrm.scene);
        renderer.dispose();
      },
    };
  } catch (err) {
    disposed = true;
    cancelAnimationFrame(frameId);
    observer?.disconnect();
    if (onVisibility) document.removeEventListener("visibilitychange", onVisibility);
    try {
      VRMUtils.deepDispose(vrm.scene);
    } finally {
      renderer?.dispose();
    }
    throw err;
  }
}
