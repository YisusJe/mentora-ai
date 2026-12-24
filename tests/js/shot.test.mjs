import { test } from "node:test";
import assert from "node:assert/strict";
import { FACE_SHOT_MAX_HEIGHT, shotFor } from "../../web/avatar/shot.js";

test("a short canvas frames her face, a tall one her bust", () => {
  assert.equal(shotFor(96), "face"); // the strip during a session
  assert.equal(shotFor(219), "face");
  assert.equal(shotFor(220), "bust");
  assert.equal(shotFor(900), "bust"); // the column when wide
});

test("the limit is 220 px", () => {
  assert.equal(FACE_SHOT_MAX_HEIGHT, 220);
});
