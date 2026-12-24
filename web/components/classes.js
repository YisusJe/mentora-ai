// Class lists shared by the interactive components (buttons, icon buttons, form controls) and by the screens' native
// checkboxes. Each is one whole string, so Tailwind finds every class by scanning this file.

// The visible focus indicator: a 2 px accent outline, 2 px away, only for keyboard focus.
export const FOCUS_RING = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent";

export const DISABLED = "disabled:cursor-not-allowed disabled:opacity-50";

// A native checkbox in the theme's accent, and the label row it goes in (the box, then its text): the whole row, at
// least 44 px tall, is the click area.
export const CHECKBOX = `size-5 shrink-0 cursor-pointer accent-accent ${FOCUS_RING}`;
export const CHECK_ROW = "flex min-h-11 cursor-pointer items-center gap-3 text-base text-text";
