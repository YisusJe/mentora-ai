// The tip of the companion's tongue ("tee hee"): VRoid has no tongue, so a small flat one with an outline is drawn,
// hung from the head bone and stuck to the middle of the lower lip's edge. It follows the lip every frame (the
// expressions move it). The face (face.js) decides how much of it shows.
import * as THREE from "three";

import { pickTongueAnchor } from "./tongue-anchor.js";

const WIDTH = 0.0085; // m
const LENGTH = 0.0075;
const NUDGE_FORWARD = 0.0012; // in front of the lip, so it does not sink into it
const TILT = THREE.MathUtils.degToRad(35); // the tip, forward, over the lip
const MOUTH_MATERIAL = /FaceMouth/;
const OPEN_MORPH = "Fcl_MTH_A";

function texture() {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 256;
  const g = canvas.getContext("2d");
  const size = 256;
  const pad = 14;
  const outline = () => {
    g.beginPath();
    g.moveTo(pad, 0);
    g.bezierCurveTo(pad, size * 0.6, size * 0.2, size - pad, size * 0.5, size - pad);
    g.bezierCurveTo(size * 0.8, size - pad, size - pad, size * 0.6, size - pad, 0);
  };
  const fill = g.createLinearGradient(0, 0, 0, size); // darker at the top, in the lip's shadow
  fill.addColorStop(0, "#d9566b");
  fill.addColorStop(0.35, "#f07a8c");
  fill.addColorStop(1, "#f6909f");
  outline();
  g.closePath();
  g.fillStyle = fill;
  g.fill();
  g.fillStyle = "rgba(255, 255, 255, 0.35)"; // highlight
  g.beginPath();
  g.ellipse(size * 0.64, size * 0.55, size * 0.09, size * 0.08, -0.4, 0, Math.PI * 2);
  g.fill();
  g.lineCap = "round";
  g.strokeStyle = "#c44a5f"; // the middle groove
  g.lineWidth = 7;
  g.beginPath();
  g.moveTo(size / 2, 8);
  g.lineTo(size / 2, size * 0.42);
  g.stroke();
  g.strokeStyle = "#8a2f3e"; // outline of the sides and the tip; not the top, where it goes into the mouth
  g.lineWidth = 10;
  outline();
  g.stroke();
  const map = new THREE.CanvasTexture(canvas);
  map.colorSpace = THREE.SRGBColorSpace;
  return map;
}

// Returns { update(amount) } (amount: 0 hidden, 1 out) or null if the model does not have VRoid's mouth.
export function createTongue(vrm) {
  let mouth = null;
  vrm.scene.traverse((object) => {
    if (!mouth && object.isSkinnedMesh && MOUTH_MATERIAL.test(object.material?.name || "")) mouth = object;
  });
  const head = vrm.humanoid?.getRawBoneNode("head");
  const openKey = mouth && Object.keys(mouth.morphTargetDictionary || {}).find((key) => key.endsWith(OPEN_MORPH));
  const boneIndex = mouth && head ? mouth.skeleton.bones.indexOf(head) : -1;
  if (!openKey || boneIndex < 0) return null;

  // From the mesh at rest to the head bone's space: the mouth depends only on that bone.
  const toHead = new THREE.Matrix4().multiplyMatrices(mouth.skeleton.boneInverses[boneIndex], mouth.bindMatrix);
  const forward = vrm.meta?.metaVersion === "0" ? -1 : 1; // VRM 0.x models face -z
  const geometry = mouth.geometry;
  const anchor = pickTongueAnchor(geometry.attributes.position.array,
    geometry.morphAttributes.position[mouth.morphTargetDictionary[openKey]].array, { forward, toward: 0 });
  if (anchor < 0) return null;

  const up = new THREE.Vector3(0, 1, 0).transformDirection(toHead);
  const ahead = new THREE.Vector3(0, 0, forward).transformDirection(toHead);
  const left = new THREE.Vector3().crossVectors(up, ahead).normalize();
  const plane = new THREE.PlaneGeometry(WIDTH, LENGTH);
  plane.translate(0, -LENGTH / 2, 0); // the top edge, on the lip
  const tongue = new THREE.Mesh(plane, new THREE.MeshBasicMaterial({ map: texture(), transparent: true, depthWrite: false }));
  tongue.renderOrder = 10; // after the face
  tongue.frustumCulled = false;
  tongue.visible = false;
  tongue.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(left, up, ahead))
    .multiply(new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(1, 0, 0), -TILT));
  head.add(tongue);

  const lip = new THREE.Vector3();
  return {
    update(amount) {
      tongue.visible = amount > 0.01;
      if (!tongue.visible) return;
      // Only the morph targets (no skinning): the head bone already moves it.
      THREE.Mesh.prototype.getVertexPosition.call(mouth, anchor, lip);
      tongue.position.copy(lip.applyMatrix4(toHead)).addScaledVector(ahead, NUDGE_FORWARD);
      tongue.scale.set(0.6 + 0.4 * amount, amount, 1); // it comes out downwards
    },
  };
}
