// The level bar (words and stories, from 1 to 20) and the companion's affection bar, in the "soft, borderless" style.
// `affection` and `affection-fill` are hooks, not styles: the affection tiers colour the fill from app.css (layer
// `components`).
import { t } from "../i18n.js";
import { affectionMeter } from "../companion/standing.js";

function make(tagName, className) {
  const node = document.createElement(tagName);
  node.className = className;
  return node;
}

// A level bar from 1 to 20 with its text; `set(level)` updates it.
export function levelBar(level) {
  const node = make("div", "flex min-w-0 flex-col gap-1");
  const bar = make("div", "h-2 overflow-hidden rounded-full bg-line");
  const fill = make("div", "h-full rounded-full bg-accent transition-[width] duration-300");
  const label = make("p", "m-0 text-xs text-muted");
  bar.appendChild(fill);
  node.append(bar, label);
  const set = (value) => {
    fill.style.width = `${value * 5}%`;
    label.textContent = t("ui.level", { level: value });
  };
  set(level);
  return { node, set };
}

// The companion's affection bar (from 0 to its maximum), with the colour of its tone; `set(data from /api/companion)`
// updates it (the fill is animated) and hides it when there is no affection (broken character.yaml).
export function affectionBar() {
  const node = make("div", "affection hidden flex min-w-0 flex-col gap-1");
  node.setAttribute("role", "meter");
  node.setAttribute("aria-label", t("ui.affection_label"));
  node.setAttribute("aria-valuemin", "0");
  node.setAttribute("aria-valuemax", "100");
  const label = make("span", "text-xs text-muted");
  const track = make("div", "h-2.5 overflow-hidden rounded-full bg-line");
  const fill = make("div", "affection-fill h-full w-0 rounded-full");
  track.appendChild(fill);
  node.append(label, track);
  const set = (data) => {
    const meter = affectionMeter(data, t);
    node.classList.toggle("hidden", !meter);
    if (!meter) return;
    node.dataset.tone = meter.tone;
    node.setAttribute("aria-valuemax", String(meter.max));
    node.setAttribute("aria-valuenow", String(meter.value));
    fill.style.width = `${meter.percent}%`;
    label.textContent = meter.label;
  };
  return { node, set };
}
