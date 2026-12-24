// Form fields in the "soft, borderless" style: a label over its control and an optional hint. The controls have no
// edge line: they take the page's tone, so on a card they stand out by tone alone. Texts come already translated.
import { DISABLED, FOCUS_RING } from "./classes.js";

// Every class is written out whole (Tailwind finds them by scanning this file and classes.js).
const CONTROL = "block w-full min-w-0 min-h-11 rounded-[10px] border-0 bg-bg px-3 py-2 text-base text-text "
  + `placeholder:text-muted ${FOCUS_RING} ${DISABLED}`;

function control(tagName, className, id) {
  const node = document.createElement(tagName);
  node.className = className;
  if (id) node.id = id;
  return node;
}

// The label (pointing at the control's id, which it needs), the control and, if there is one, the hint under it.
export function field({ label, control: input, hint }) {
  if (!input?.id) throw new Error("field(): the control needs an id for its label");
  const node = document.createElement("div");
  node.className = "flex min-w-0 flex-col gap-1.5";
  const caption = document.createElement("label");
  caption.className = "text-sm font-semibold text-text wrap-anywhere";
  caption.htmlFor = input.id;
  caption.textContent = label;
  node.append(caption, input);
  if (hint) {
    const note = document.createElement("p");
    note.className = "m-0 text-sm text-muted wrap-anywhere";
    note.textContent = hint;
    node.append(note);
  }
  return node;
}

export function textInput({ id, placeholder, maxLength }) {
  const node = control("input", CONTROL, id);
  node.type = "text";
  if (placeholder) node.placeholder = placeholder;
  if (maxLength) node.maxLength = maxLength;
  return node;
}

export function textArea({ id, rows, placeholder }) {
  const node = control("textarea", `${CONTROL} resize-y`, id);
  if (rows) node.rows = rows;
  if (placeholder) node.placeholder = placeholder;
  return node;
}

// An empty selector: the caller adds its options.
export function select({ id }) {
  return control("select", `${CONTROL} cursor-pointer`, id);
}
