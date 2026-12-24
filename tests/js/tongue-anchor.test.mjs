import assert from "node:assert/strict";
import { test } from "node:test";

import { pickTongueAnchor } from "../../web/avatar/tongue-anchor.js";

// Una boca de juguete: [x, y, z] de cada vértice y cuánto baja (dy) al abrir la boca.
function mouth(vertices) {
  return {
    positions: Float32Array.from(vertices.flatMap((v) => v.at)),
    openDeltas: Float32Array.from(vertices.flatMap((v) => [0, v.dy, 0])),
  };
}

const VRM1_MOUTH = mouth([
  { at: [0, 1.376, 0.072], dy: 0.007 }, // labio de arriba: sube al abrir
  { at: [0.006, 1.376, 0.071], dy: 0.007 },
  { at: [0, 1.367, 0.069], dy: -0.0096 }, // borde del labio de abajo: lo que más baja
  { at: [0.0037, 1.367, 0.069], dy: -0.0096 },
  { at: [-0.0037, 1.367, 0.069], dy: -0.0096 },
  { at: [0.004, 1.362, 0.069], dy: -0.005 }, // más abajo en el labio: baja menos
  { at: [0.006, 1.366, 0.04], dy: -0.012 }, // dentro de la boca: baja más, pero no se ve
]);

test("picks the lower lip edge vertex nearest the chosen side", () => {
  const { positions, openDeltas } = VRM1_MOUTH;
  assert.equal(pickTongueAnchor(positions, openDeltas, { forward: 1, toward: 0.006 }), 3);
  assert.equal(pickTongueAnchor(positions, openDeltas, { forward: 1, toward: -0.006 }), 4);
});

test("ignores vertices deep inside the mouth even if they move more", () => {
  const { positions, openDeltas } = VRM1_MOUTH;
  assert.notEqual(pickTongueAnchor(positions, openDeltas, { forward: 1, toward: 0.006 }), 6);
});

test("a VRM 0.x mouth looks towards -z", () => {
  const mirrored = mouth([
    { at: [0, 1.376, -0.072], dy: 0.007 },
    { at: [0, 1.367, -0.069], dy: -0.0096 },
    { at: [-0.0037, 1.367, -0.069], dy: -0.0096 },
    { at: [0, 1.366, 0.08], dy: -0.02 }, // la nuca: «delante» solo si se mirara hacia +z
  ]);
  assert.equal(pickTongueAnchor(mirrored.positions, mirrored.openDeltas, { forward: -1, toward: -0.006 }), 2);
});

test("returns -1 when nothing in front opens downwards", () => {
  const closed = mouth([{ at: [0, 1.376, 0.072], dy: 0.007 }, { at: [0.004, 1.37, 0.071], dy: 0 }]);
  assert.equal(pickTongueAnchor(closed.positions, closed.openDeltas, { forward: 1, toward: 0.006 }), -1);
  assert.equal(pickTongueAnchor(new Float32Array(), new Float32Array(), { forward: 1, toward: 0.006 }), -1);
});
