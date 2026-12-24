// The header's menu and its profile button, and the screens they show. What each screen loads when it is shown is up
// to `onShow(id)`.
import { $, notInitialized } from "./ui.js";
import { cancelPracticeRecording } from "./session/recorder.js";

// Set by initNav.
let onShow = notInitialized("initNav");

// The menu's items, one button per screen but Profile.
const menuItems = () => [...$("main-nav").children];
// What changes the screen: the menu's items and the profile button. Each names its screen in data-screen (shell.js);
// the screen's panel is #tab-<screen>.
const switches = () => [...menuItems(), $("profile-btn")];

// Marks the edges of the menu's row behind which items hide (data-fade: "start", "end" or "both"; none while every
// item is in view), for the stylesheet to fade them out.
function markHiddenEdges(menu) {
  const start = menu.scrollLeft > 1;
  const end = menu.scrollLeft + menu.clientWidth < menu.scrollWidth - 1;
  if (start && end) menu.dataset.fade = "both";
  else if (start) menu.dataset.fade = "start";
  else if (end) menu.dataset.fade = "end";
  else delete menu.dataset.fade;
}

export function initNav(callbacks) {
  ({ onShow } = callbacks);
  for (const node of switches()) node.addEventListener("click", () => showScreen(node.dataset.screen));
  // The hidden edges change when the row slides and when its width does (the window, the header shown again).
  const menu = $("main-nav");
  const mark = () => markHiddenEdges(menu);
  menu.addEventListener("scroll", mark, { passive: true });
  new ResizeObserver(mark).observe(menu);
}

// Shows the screen `id` (the data-screen of a switch): its panel is the only one shown, its menu item (or the profile
// button) is marked as the current page and slid into view (a narrow row may hide it), and `onShow(id)` loads what it
// needs.
export function showScreen(id) {
  const all = switches();
  if (!all.some((node) => node.dataset.screen === id)) throw new Error(`Unknown screen "${id}"`);
  cancelPracticeRecording(); // no recording goes on (nor is assessed) in a screen that is no longer shown
  for (const node of all) {
    if (node.dataset.screen === id) node.setAttribute("aria-current", "page");
    else node.removeAttribute("aria-current");
  }
  for (const panel of document.querySelectorAll(".tab-panel")) {
    panel.classList.toggle("hidden", panel.id !== `tab-${id}`);
  }
  $("setup").classList.toggle("wide", id === "stories");
  menuItems().find((item) => item.dataset.screen === id)?.scrollIntoView({ block: "nearest", inline: "nearest" });
  onShow(id);
}

// Off while a session is on screen: the menu and the profile button stop taking clicks and the focus (inert), and the
// body's data-session lets the stylesheet dim them (wide and medium) or hide the whole header (narrow).
export function setNavEnabled(enabled) {
  $("main-nav").inert = !enabled;
  $("profile-btn").inert = !enabled;
  document.body.toggleAttribute("data-session", !enabled);
}
