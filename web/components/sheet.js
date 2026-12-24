// A bottom sheet: a modal dialog that slides up from the bottom over a dimmed page (on narrow screens, the feedback of
// a turn). While it is open the focus stays inside it and the page behind does not scroll; Escape, a tap on the dimmed
// page, its close button or a drag down of its top bar close it, and the focus goes back to whoever opened it.
// The caller puts `node` in the page once and fills `body`; the label comes already translated.
import { t } from "../i18n.js";
import { iconButton } from "./button.js";
import { FOCUS_RING } from "./classes.js";

// How far the top bar has to be dragged down to close the sheet; a shorter drag springs back.
export const CLOSE_DISTANCE_PX = 80;

export function shouldDismiss(dy) {
  return dy >= CLOSE_DISTANCE_PX;
}

// The element Tab (or Shift+Tab, `backwards`) moves to among `count` in a loop, from the one at `current` (-1 when the
// focus is on none of them: then the first, or the last backwards). -1 when there is none.
export function nextFocusIndex(count, current, backwards) {
  if (count <= 0) return -1;
  if (current < 0 || current >= count) return backwards ? count - 1 : 0;
  return backwards ? (current - 1 + count) % count : (current + 1) % count;
}

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js). The panel and the
// backdrop come in from their `starting:` values when the sheet stops being hidden, without animation if the system
// asks for less motion; a drag moves the panel with an inline transform. The body keeps a margin around it so that
// its focus ring (when it is a Tab stop) is not cut off by the edges of the screen.
const ROOT = "fixed inset-0 z-50 flex flex-col justify-end outline-none";
const BACKDROP = "absolute inset-0 bg-scrim transition-opacity duration-300 starting:opacity-0 "
  + "motion-reduce:transition-none";
const PANEL = "relative mx-auto flex max-h-[85dvh] w-full max-w-2xl min-w-0 flex-col rounded-t-[16px] bg-card "
  + "text-text shadow-sheet transition-transform duration-300 ease-out starting:translate-y-full "
  + "motion-reduce:transition-none";
const GRIP = "relative flex shrink-0 cursor-grab touch-none select-none justify-end px-2 pt-2 active:cursor-grabbing";
const HANDLE = "pointer-events-none absolute left-1/2 top-2.5 h-1 w-9 -translate-x-1/2 rounded-full bg-muted/40";
const BODY = "mx-2 mb-2 flex min-h-0 min-w-0 flex-col gap-3 overflow-y-auto overscroll-contain rounded-[10px] px-2 "
  + `pb-2 ${FOCUS_RING}`;

const CONTROLS = new Set(["BUTTON", "INPUT", "SELECT", "TEXTAREA"]);

function make(tagName, className) {
  const node = document.createElement(tagName);
  node.className = className;
  return node;
}

// Whether Tab can land on `node`: an enabled control, a link or an element with a tabindex of 0 or more, shown.
function tabbable(node) {
  const index = node.getAttribute("tabindex");
  let candidate;
  if (index !== null) candidate = Number(index) >= 0;
  else if (CONTROLS.has(node.tagName)) candidate = node.type !== "hidden";
  else candidate = node.tagName === "A" && node.getAttribute("href") !== null;
  return candidate && !node.disabled && node.checkVisibility?.({ visibilityProperty: true }) !== false;
}

// The elements Tab can land on inside `root`, in page order.
function tabbables(root) {
  const found = [];
  for (const child of root.children) {
    if (tabbable(child)) found.push(child);
    found.push(...tabbables(child));
  }
  return found;
}

// Stops the page behind from scrolling. Hiding its scrollbar would widen the page, so the scrollbar's width is added to
// its right padding and nothing moves. Returns the function that puts back exactly the inline styles it had.
function lockPage() {
  const page = document.documentElement;
  const { overflow, paddingRight } = page.style;
  const scrollbar = window.innerWidth - page.clientWidth;
  if (scrollbar > 0) {
    const padding = Number.parseFloat(window.getComputedStyle(page).paddingRight) || 0;
    page.style.paddingRight = `${padding + scrollbar}px`;
  }
  page.style.overflow = "hidden";
  return () => {
    page.style.overflow = overflow;
    page.style.paddingRight = paddingRight;
  };
}

// Whether `target` is a control (or inside one) under `area`: a drag that starts there is not a drag of the sheet.
function onControl(target, area) {
  for (let node = target; node && node !== area; node = node.parentNode) {
    if (CONTROLS.has(node.tagName) || node.tagName === "A") return true;
  }
  return false;
}

export function createSheet({ label, onClose }) {
  const node = make("div", ROOT);
  node.setAttribute("role", "dialog");
  node.setAttribute("aria-modal", "true");
  node.setAttribute("aria-label", label);
  node.setAttribute("tabindex", "-1"); // takes the focus when there is nothing else to focus inside
  node.hidden = true;

  const backdrop = make("div", BACKDROP);
  const panel = make("div", PANEL);
  const grip = make("div", GRIP);
  const handle = make("div", HANDLE);
  handle.setAttribute("aria-hidden", "true");
  const body = make("div", BODY);
  const closeButton = iconButton({ icon: "x", label: t("components.close"), variant: "ghost", onClick: () => close() });
  grip.append(handle, closeButton);
  panel.append(grip, body);
  node.append(backdrop, panel);

  let open = false;
  let opener = null; // whom the focus goes back to
  let previous = null; // what had the focus when the sheet opened
  let unlockPage = null;
  let drag = null; // { id, startY } while the top bar is being dragged

  // The body is a Tab stop when it scrolls and holds nothing Tab can reach (the rule browsers follow for scroll
  // containers), so the keyboard can still scroll it; with a control inside, the arrows scroll it from there.
  function syncBodyStop() {
    if (body.scrollHeight > body.clientHeight && tabbables(body).length === 0) body.setAttribute("tabindex", "0");
    else body.removeAttribute("tabindex");
  }

  function onKey(event) {
    if (event.defaultPrevented) return;
    if (event.key === "Escape") {
      event.preventDefault();
      close();
    } else if (event.key === "Tab") {
      event.preventDefault();
      syncBodyStop(); // its content or the window may have changed since the sheet opened
      const items = tabbables(panel);
      const next = nextFocusIndex(items.length, items.indexOf(document.activeElement), event.shiftKey);
      (items[next] ?? node).focus();
    }
  }

  function resetDrag() {
    drag = null;
    panel.style.transition = "";
    panel.style.transform = "";
  }

  function show(from) {
    if (open) return;
    open = true;
    opener = from ?? null;
    previous = document.activeElement;
    unlockPage = lockPage();
    node.hidden = false;
    body.scrollTop = 0;
    syncBodyStop();
    document.addEventListener("keydown", onKey);
    // The panel is still sliding in from below the screen: focusing must not scroll anything to reach it.
    (tabbables(panel)[0] ?? node).focus({ preventScroll: true });
  }

  function close() {
    if (!open) return;
    open = false;
    document.removeEventListener("keydown", onKey);
    resetDrag();
    node.hidden = true;
    unlockPage();
    unlockPage = null;
    const back = [opener, previous].find((candidate) => candidate?.isConnected);
    opener = null;
    previous = null;
    back?.focus();
    onClose?.();
  }

  backdrop.addEventListener("click", () => close());

  grip.addEventListener("pointerdown", (event) => {
    if (!open || drag || event.button > 0 || onControl(event.target, grip)) return;
    drag = { id: event.pointerId, startY: event.clientY };
    panel.style.transition = "none"; // the panel follows the finger, without easing
    try {
      grip.setPointerCapture(event.pointerId);
    } catch {
      // A synthetic event has no active pointer to capture: the drag still works while it stays on the bar.
    }
  });
  grip.addEventListener("pointermove", (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    panel.style.transform = `translateY(${Math.max(0, event.clientY - drag.startY)}px)`;
  });
  const release = (event) => {
    if (!drag || event.pointerId !== drag.id) return;
    const dy = event.clientY - drag.startY;
    resetDrag(); // springs back, unless it closes now
    if (event.type === "pointerup" && shouldDismiss(dy)) close();
  };
  grip.addEventListener("pointerup", release);
  grip.addEventListener("pointercancel", release);

  return { node, body, open: show, close, isOpen: () => open };
}
