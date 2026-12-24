// A small label on a soft tone ("level 9 of 20", "approved"…). The text comes already translated.

// Every class is written out whole (Tailwind finds them by scanning this file).
const BASE = "inline-flex max-w-full items-center rounded-md px-2 py-0.5 text-xs font-semibold leading-snug wrap-anywhere";

const TONES = {
  neutral: "bg-line text-text",
  accent: "bg-accent-soft text-accent-strong",
  ok: "bg-ok-soft text-ok-strong",
  bad: "bg-bad-soft text-bad",
};

export function tag(text, tone = "neutral") {
  if (!Object.hasOwn(TONES, tone)) throw new Error(`Unknown tag tone "${tone}"`);
  const node = document.createElement("span");
  node.className = `${BASE} ${TONES[tone]}`;
  node.textContent = text;
  return node;
}
