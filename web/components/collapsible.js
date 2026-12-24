// A collapsible panel (on narrow screens, the story help and the lesson card under the session bar): a header button
// that shows or hides its body. It is not a dialog: it neither traps the focus nor covers anything. The title comes
// already translated.
import { FOCUS_RING } from "./classes.js";
import { icon } from "./icons.js";

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js). The chevron turns when
// the button says it is expanded.
const PANEL = "flex min-w-0 flex-col rounded-[14px] bg-card text-text";
const TOGGLE = "group flex min-h-11 w-full min-w-0 items-center justify-between gap-2 rounded-[14px] border-0 "
  + "bg-transparent px-4 py-2 text-left text-base font-semibold text-text cursor-pointer transition-colors "
  + `hover:bg-accent-soft ${FOCUS_RING}`;
const TITLE = "min-w-0 wrap-anywhere";
const CHEVRON = "shrink-0 text-muted transition-transform duration-200 group-aria-expanded:rotate-180 "
  + "motion-reduce:transition-none";
const BODY = "flex min-w-0 flex-col gap-2 px-4 pb-4 pt-1";

let made = 0; // numbers the bodies' ids, which aria-controls points at

function make(tagName, className) {
  const node = document.createElement(tagName);
  node.className = className;
  return node;
}

// `onToggle(open)` runs when the user opens or closes it, not on setOpen() from code.
export function createCollapsible({ title, open = true, onToggle }) {
  made += 1;
  const node = make("div", PANEL);
  const toggle = make("button", TOGGLE);
  toggle.type = "button";
  const caption = make("span", TITLE);
  caption.textContent = title;
  const chevron = icon("chevron-down");
  chevron.setAttribute("class", CHEVRON);
  toggle.append(caption, chevron);
  const body = make("div", BODY);
  body.id = `collapsible-${made}`;
  toggle.setAttribute("aria-controls", body.id);
  node.append(toggle, body);

  let expanded = false;
  const setOpen = (value) => {
    expanded = Boolean(value);
    toggle.setAttribute("aria-expanded", String(expanded));
    body.hidden = !expanded;
  };
  setOpen(open);
  toggle.addEventListener("click", () => {
    setOpen(!expanded);
    onToggle?.(expanded);
  });

  return {
    node,
    body,
    setOpen,
    isOpen: () => expanded,
    setTitle: (text) => { caption.textContent = text; },
  };
}
