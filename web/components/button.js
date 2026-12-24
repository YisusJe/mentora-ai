// Buttons in the "soft, borderless" style: the primary one filled with the accent, the others on a soft tone (or none),
// 10 px corners, a visible focus indicator and a hit area of at least 44 x 44 px. The label comes already translated.
import { DISABLED, FOCUS_RING } from "./classes.js";
import { icon } from "./icons.js";

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js).
const BASE = "inline-flex max-w-full items-center justify-center rounded-[10px] border-0 text-center font-semibold "
  + `leading-snug wrap-anywhere cursor-pointer transition-colors ${FOCUS_RING} ${DISABLED}`;

// sm looks smaller, but a transparent ::before keeps the hit area at 44 px (36 px + 4 px on each side).
const SIZES = {
  md: "min-h-11 min-w-11 gap-2 px-4 py-2 text-base",
  sm: "relative min-h-9 min-w-9 gap-1.5 px-3 py-1 text-sm before:absolute before:-inset-1",
};

const VARIANTS = {
  primary: "bg-accent text-on-accent enabled:hover:bg-accent-strong",
  tonal: "bg-accent-soft text-accent-strong enabled:hover:bg-accent/20",
  ghost: "bg-transparent text-muted enabled:hover:bg-accent-soft enabled:hover:text-accent-strong",
  danger: "bg-bad-soft text-bad enabled:hover:bg-bad enabled:hover:text-on-bad",
};

const ICON_BASE = "inline-flex size-11 shrink-0 items-center justify-center rounded-[10px] border-0 p-0 cursor-pointer "
  + `transition-colors ${FOCUS_RING} ${DISABLED}`;

function variantClasses(variant) {
  if (!Object.hasOwn(VARIANTS, variant)) throw new Error(`Unknown button variant "${variant}"`);
  return VARIANTS[variant];
}

// The classes of a button (also for an element that only has to look like one).
export function buttonClasses(variant, size = "md") {
  if (!Object.hasOwn(SIZES, size)) throw new Error(`Unknown button size "${size}"`);
  return `${BASE} ${SIZES[size]} ${variantClasses(variant)}`;
}

function baseButton(className, onClick, id) {
  const node = document.createElement("button");
  node.type = "button";
  node.className = className;
  if (id) node.id = id;
  if (onClick) node.addEventListener("click", onClick);
  return node;
}

// A button with its label and, before it, an optional icon.
export function button({ label, variant = "tonal", size = "md", icon: iconName, onClick, id }) {
  const node = baseButton(buttonClasses(variant, size), onClick, id);
  if (iconName) node.append(icon(iconName, { size: size === "sm" ? 16 : 20 }));
  node.append(label);
  return node;
}

// A 44 x 44 px button with only an icon; `label` is its accessible name and its tooltip, so it is required.
export function iconButton({ icon: iconName, label, variant = "tonal", onClick, id }) {
  if (!label) throw new Error("iconButton(): it needs a label, its accessible name");
  const node = baseButton(`${ICON_BASE} ${variantClasses(variant)}`, onClick, id);
  node.setAttribute("aria-label", label);
  node.setAttribute("title", label);
  node.append(icon(iconName));
  return node;
}
