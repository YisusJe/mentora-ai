// Where the companion's tongue peeks out: at the edge of the lower lip, which drops the most when she opens her mouth.
// Without three.js, so it can be tested with `node --test`.
const FRONT_DEPTH = 0.004; // m: only the front surface of the mouth (inside, the mouth also drops when it opens)
const LOWER_LIP_SHARE = 0.8; // the lip's edge drops at least this share of the largest drop

// positions and openDeltas: [x, y, z] of each vertex of the mouth and its displacement when it opens (the "A").
// forward: +1 if the face looks towards +z (VRM 1.0), -1 towards -z (VRM 0.x). toward: the x it gets closest to (the
// tongue's side). Returns the index of the vertex, or -1 if no lip drops.
export function pickTongueAnchor(positions, openDeltas, { forward, toward }) {
  const count = Math.floor(positions.length / 3);
  let front = -Infinity;
  for (let i = 0; i < count; i++) front = Math.max(front, forward * positions[i * 3 + 2]);
  const inFront = (i) => forward * positions[i * 3 + 2] > front - FRONT_DEPTH;
  let lowest = 0;
  for (let i = 0; i < count; i++) if (inFront(i)) lowest = Math.min(lowest, openDeltas[i * 3 + 1]);
  if (lowest >= 0) return -1;
  let anchor = -1;
  let best = Infinity;
  for (let i = 0; i < count; i++) {
    if (!inFront(i) || openDeltas[i * 3 + 1] > lowest * LOWER_LIP_SHARE) continue;
    const distance = Math.abs(positions[i * 3] - toward);
    if (distance < best) {
      best = distance;
      anchor = i;
    }
  }
  return anchor;
}
