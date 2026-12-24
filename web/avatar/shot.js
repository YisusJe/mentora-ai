// Which shot the companion's camera takes for the height of her canvas: on a short strip her bust would leave her face
// a few pixels tall, so it frames only her head. Without three.js, so it can be tested with `node --test`.

// Below this height (in CSS pixels) the canvas shows her face; from it up, her bust.
export const FACE_SHOT_MAX_HEIGHT = 220;

// height: the canvas's height in CSS pixels. Returns "face" or "bust".
export function shotFor(height) {
  return height < FACE_SHOT_MAX_HEIGHT ? "face" : "bust";
}
