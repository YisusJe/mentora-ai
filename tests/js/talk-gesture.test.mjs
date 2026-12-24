// The hold-to-talk gesture of the session's microphone (web/session/talk-gesture.js): one test per row of its table,
// plus the sequences that keep a recording from being sent twice or left behind.
import { test } from "node:test";
import assert from "node:assert/strict";
import { CANCEL_DISTANCE_PX, IDLE, talkGesture } from "../../web/session/talk-gesture.js";

const RECORDING = { phase: "recording", originX: 300 };
const ARMED = { phase: "cancel-armed", originX: 300 };
const FROM_KEYBOARD = { phase: "recording", originX: null };

// Runs `events` from `state` and returns the last state and every effect, in order.
function run(state, events) {
  const effects = [];
  for (const event of events) {
    const result = talkGesture(state, event);
    state = result.state;
    effects.push(result.effect);
  }
  return { state, effects };
}

test("the cancel distance is 80 px and the gesture starts at rest", () => {
  assert.equal(CANCEL_DISTANCE_PX, 80);
  assert.equal(IDLE.phase, "idle");
});

test("idle + press: recording, keeping where it was pressed, and start", () => {
  assert.deepEqual(talkGesture(IDLE, { type: "press", x: 300 }), { state: RECORDING, effect: "start" });
  // the space bar presses without a position
  assert.deepEqual(talkGesture(IDLE, { type: "press" }), { state: FROM_KEYBOARD, effect: "start" });
});

test("recording + a move of 80 px or more to the left: cancel-armed, without effect", () => {
  assert.deepEqual(talkGesture(RECORDING, { type: "move", x: 300 - CANCEL_DISTANCE_PX }), { state: ARMED, effect: null });
  assert.deepEqual(talkGesture(RECORDING, { type: "move", x: 0 }), { state: ARMED, effect: null });
});

test("cancel-armed + a move back to less than 80 px: recording, without effect", () => {
  assert.deepEqual(talkGesture(ARMED, { type: "move", x: 300 - CANCEL_DISTANCE_PX + 1 }), { state: RECORDING, effect: null });
  assert.deepEqual(talkGesture(ARMED, { type: "move", x: 400 }), { state: RECORDING, effect: null });
});

test("recording + release, timeout or lost: idle and send", () => {
  for (const type of ["release", "timeout", "lost"]) {
    assert.deepEqual(talkGesture(RECORDING, { type }), { state: IDLE, effect: "send" }, type);
  }
});

test("cancel-armed + release or lost: idle and cancel", () => {
  for (const type of ["release", "lost"]) {
    assert.deepEqual(talkGesture(ARMED, { type }), { state: IDLE, effect: "cancel" }, type);
  }
});

test("cancel-armed + timeout: idle and send (the cut at 300 s still sends)", () => {
  assert.deepEqual(talkGesture(ARMED, { type: "timeout" }), { state: IDLE, effect: "send" });
});

test("recording or cancel-armed + escape: idle and cancel", () => {
  for (const state of [RECORDING, ARMED, FROM_KEYBOARD]) {
    assert.deepEqual(talkGesture(state, { type: "escape" }), { state: IDLE, effect: "cancel" }, state.phase);
  }
});

test("any other case: the same state, without effect", () => {
  const unchanged = [
    [IDLE, { type: "move", x: 0 }],
    [IDLE, { type: "release" }],
    [IDLE, { type: "escape" }],
    [IDLE, { type: "timeout" }],
    [IDLE, { type: "lost" }],
    [RECORDING, { type: "press", x: 10 }],
    [RECORDING, { type: "move", x: 300 - CANCEL_DISTANCE_PX + 1 }], // not far enough
    [RECORDING, { type: "move", x: 500 }], // to the right
    [ARMED, { type: "press", x: 10 }],
    [ARMED, { type: "move", x: 300 - CANCEL_DISTANCE_PX }], // still far enough
    [ARMED, { type: "move" }], // without a position
    [RECORDING, { type: "nope" }],
  ];
  for (const [state, event] of unchanged) {
    assert.deepEqual(talkGesture(state, event), { state, effect: null }, `${state.phase} + ${event.type}`);
  }
});

test("a move after a press with the space bar (no position) does nothing", () => {
  for (const x of [-1000, 0, 1000]) {
    assert.deepEqual(talkGesture(FROM_KEYBOARD, { type: "move", x }), { state: FROM_KEYBOARD, effect: null });
  }
});

test("press then release starts and then sends, once each", () => {
  const { state, effects } = run(IDLE, [{ type: "press", x: 300 }, { type: "release" }]);
  assert.deepEqual(effects, ["start", "send"]);
  assert.deepEqual(state, IDLE);
  // the same with the space bar
  assert.deepEqual(run(IDLE, [{ type: "press" }, { type: "release" }]).effects, ["start", "send"]);
});

test("a release at rest has no effect, and a second press while recording gives no second start", () => {
  assert.equal(talkGesture(IDLE, { type: "release" }).effect, null);
  const { state, effects } = run(IDLE, [{ type: "press", x: 300 }, { type: "press", x: 300 }, { type: "release" },
    { type: "release" }]);
  assert.deepEqual(effects, ["start", null, "send", null]);
  assert.deepEqual(state, IDLE);
});

test("dragging left arms the cancel, coming back disarms it, and releasing while armed cancels", () => {
  const { state, effects } = run(IDLE, [
    { type: "press", x: 300 },
    { type: "move", x: 250 }, // 50 px: still recording
    { type: "move", x: 210 }, // 90 px: armed
    { type: "move", x: 240 }, // 60 px: recording again
    { type: "move", x: 200 }, // 100 px: armed
    { type: "release" },
  ]);
  assert.deepEqual(effects, ["start", null, null, null, null, "cancel"]);
  assert.deepEqual(state, IDLE);
});
