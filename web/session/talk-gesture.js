// The hold-to-talk gesture of the session's microphone, as a pure state machine (no DOM, no recording): the button and
// the space bar feed it events and session.js turns its effects into the recorder's actions ("start" records, "send"
// stops and sends the turn, "cancel" stops and drops it).
//
// Phases: "idle"; "recording" (held down); "cancel-armed" (held down and dragged at least CANCEL_DISTANCE_PX to the
// left of where it was pressed: releasing now cancels). Events: { type: "press", x? } (x: where the pointer pressed;
// none with the space bar), { type: "move", x }, { type: "release" }, { type: "escape" }, { type: "timeout" } (the cut
// at the longest recording, which still sends) and { type: "lost" } (the pointer was cancelled or its capture lost).

// How far to the left of where it was pressed the pointer has to be dragged to arm the cancel.
export const CANCEL_DISTANCE_PX = 80;

export const IDLE = Object.freeze({ phase: "idle" });

// The state after `event` and its effect ("start", "send", "cancel" or null). Anything the table does not name leaves
// the state as it is, without effect: a press while held, a move without a position to compare with (a press with the
// space bar, or a move without x), a release at rest. (`current`, not `state`: the name of session/state.js's export.)
export function talkGesture(current, event) {
  const same = { state: current, effect: null };
  if (current.phase === "idle") {
    return event.type === "press" ? { state: { phase: "recording", originX: event.x ?? null }, effect: "start" } : same;
  }
  if (current.phase !== "recording" && current.phase !== "cancel-armed") return same;
  const armed = current.phase === "cancel-armed";
  switch (event.type) {
    case "move": {
      if (current.originX === null || !Number.isFinite(event.x)) return same;
      const farEnough = current.originX - event.x >= CANCEL_DISTANCE_PX;
      if (farEnough === armed) return same;
      return { state: { ...current, phase: farEnough ? "cancel-armed" : "recording" }, effect: null };
    }
    case "release":
    case "lost":
      return { state: IDLE, effect: armed ? "cancel" : "send" };
    case "timeout":
      return { state: IDLE, effect: "send" };
    case "escape":
      return { state: IDLE, effect: "cancel" };
    default:
      return same;
  }
}
