// The base components (web/components/): their classes, the icons, and the nodes they build, in the fake browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { FakeEvent, installFakeBrowser } from "./support/fake-browser.mjs";
import { ICONS, icon } from "../../web/components/icons.js";
import { button, buttonClasses, iconButton } from "../../web/components/button.js";
import { DISABLED, FOCUS_RING } from "../../web/components/classes.js";
import { field, select, textArea, textInput } from "../../web/components/field.js";
import { card } from "../../web/components/card.js";
import { tag } from "../../web/components/tag.js";
import { affectionBar, levelBar } from "../../web/components/level-bar.js";
import { CLOSE_DISTANCE_PX, createSheet, nextFocusIndex, shouldDismiss } from "../../web/components/sheet.js";
import { createCollapsible } from "../../web/components/collapsible.js";
import { createTranslator, setTranslator } from "../../web/i18n.js";

const SVG_NS = "http://www.w3.org/2000/svg";
const ICON_NAMES = ["mic", "rotate-ccw", "volume-2", "user", "play", "square", "pencil", "x", "chevron-down",
  "chevron-up", "arrow-left", "trash-2", "check", "lightbulb", "sparkles", "plus"];

const { document } = installFakeBrowser({ webDir: WEB, languages: ["en"], routes: {} });
const en = JSON.parse(readFileSync(join(WEB, "locales", "en.json"), "utf8"));
setTranslator(createTranslator("en", en));

const elements = (node) => [...node.childNodes].filter((child) => child.nodeType === 1);

test("buttonClasses gives a different, non-empty string per variant and size, and throws on anything else", () => {
  const variants = ["primary", "tonal", "ghost", "danger"].map((variant) => buttonClasses(variant));
  for (const classes of variants) assert.ok(typeof classes === "string" && classes.trim(), classes);
  assert.equal(new Set(variants).size, 4);
  assert.notEqual(buttonClasses("primary"), buttonClasses("tonal"));
  assert.equal(buttonClasses("tonal"), buttonClasses("tonal", "md"));
  assert.notEqual(buttonClasses("tonal", "sm"), buttonClasses("tonal", "md"));
  assert.throws(() => buttonClasses("nope"), /nope/);
  assert.throws(() => buttonClasses("primary", "xl"), /xl/);
});

test("ICONS has every icon of the list, each an array of [tag, attrs]", () => {
  for (const name of ICON_NAMES) {
    const shape = ICONS[name];
    assert.ok(Array.isArray(shape) && shape.length > 0, name);
    for (const part of shape) {
      assert.ok(Array.isArray(part) && part.length === 2, name);
      const [tagName, attrs] = part;
      assert.equal(typeof tagName, "string", name);
      assert.ok(attrs && typeof attrs === "object" && !Array.isArray(attrs), name);
    }
  }
});

test("icon builds a hidden SVG of the given size from ICONS, and throws on an unknown name", () => {
  const svg = icon("mic");
  assert.equal(svg.tagName, "svg");
  assert.equal(svg.namespaceURI, SVG_NS);
  assert.equal(svg.getAttribute("aria-hidden"), "true");
  assert.equal(svg.getAttribute("viewBox"), "0 0 24 24");
  assert.equal(svg.getAttribute("stroke"), "currentColor");
  assert.equal(svg.getAttribute("width"), "20");
  assert.equal(svg.getAttribute("height"), "20");
  const parts = elements(svg);
  assert.deepEqual(parts.map((part) => part.tagName), ICONS.mic.map(([tagName]) => tagName));
  assert.ok(parts.every((part) => part.namespaceURI === SVG_NS));
  assert.equal(parts[0].getAttribute("d"), ICONS.mic[0][1].d);
  assert.equal(icon("x", { size: 16 }).getAttribute("width"), "16");
  assert.throws(() => icon("nope"), /nope/);
  assert.throws(() => icon("toString"), /toString/);
});

test("button: a type=button with its classes, id, optional icon first, label and click handler", () => {
  let clicks = 0;
  const node = button({ label: "Start", variant: "primary", icon: "mic", onClick: () => { clicks += 1; }, id: "kit-start" });
  assert.equal(node.tagName, "BUTTON");
  assert.equal(node.type, "button");
  assert.equal(node.id, "kit-start");
  assert.equal(node.className, buttonClasses("primary", "md"));
  assert.equal(elements(node)[0].tagName, "svg");
  assert.equal(node.textContent, "Start");
  node.click();
  assert.equal(clicks, 1);
  const plain = button({ label: "Later", size: "sm" });
  assert.equal(plain.className, buttonClasses("tonal", "sm"));
  assert.equal(elements(plain).length, 0);
  assert.equal(plain.id, "");
  assert.throws(() => button({ label: "x", variant: "nope" }), /nope/);
});

test("iconButton: only the icon, named by aria-label and title, at least 44 px", () => {
  let clicks = 0;
  const node = iconButton({ icon: "trash-2", label: "Remove", variant: "danger", onClick: () => { clicks += 1; } });
  assert.equal(node.type, "button");
  assert.equal(node.getAttribute("aria-label"), "Remove");
  assert.equal(node.getAttribute("title"), "Remove");
  assert.equal(node.textContent, "");
  assert.deepEqual(elements(node).map((child) => child.tagName), ["svg"]);
  assert.ok(node.className.split(" ").includes("size-11"), node.className);
  node.click();
  assert.equal(clicks, 1);
  assert.notEqual(iconButton({ icon: "x", label: "Close" }).className, node.className);
  assert.throws(() => iconButton({ icon: "x", label: "Close", variant: "nope" }), /nope/);
  assert.throws(() => iconButton({ icon: "x" }), /label/); // never an aria-label="undefined"
  assert.throws(() => iconButton({ icon: "x", label: "" }), /label/);
});

test("buttons and form controls share one focus ring and disabled look", () => {
  const shared = [...FOCUS_RING.split(" "), ...DISABLED.split(" ")];
  const lists = [buttonClasses("primary"), buttonClasses("ghost", "sm"),
    iconButton({ icon: "x", label: "Close" }).className, textInput({ id: "kit-a" }).className,
    textArea({ id: "kit-b" }).className, select({ id: "kit-c" }).className];
  for (const list of lists) {
    for (const name of shared) assert.ok(list.split(" ").includes(name), `${name} in ${list}`);
  }
});

test("field: a label pointing at the control's id, the control and an optional hint", () => {
  const input = textInput({ id: "kit-topic", placeholder: "my last project", maxLength: 120 });
  assert.equal(input.tagName, "INPUT");
  assert.equal(input.type, "text");
  assert.equal(input.placeholder, "my last project");
  assert.equal(input.maxLength, 120);
  const node = field({ label: "Topic", control: input, hint: "Optional" });
  const [label, control, hint] = elements(node);
  assert.equal(label.tagName, "LABEL");
  assert.equal(label.htmlFor, "kit-topic");
  assert.equal(label.textContent, "Topic");
  assert.equal(control, input);
  assert.equal(hint.textContent, "Optional");
  assert.equal(elements(field({ label: "Notes", control: textArea({ id: "kit-notes", rows: 4 }) })).length, 2);
  assert.throws(() => field({ label: "No id", control: select({}) }), /id/);
});

test("textArea and select carry their id and options", () => {
  const area = textArea({ id: "kit-notes", rows: 4, placeholder: "Write here" });
  assert.equal(area.tagName, "TEXTAREA");
  assert.equal(area.id, "kit-notes");
  assert.equal(area.rows, 4);
  assert.equal(area.placeholder, "Write here");
  const menu = select({ id: "kit-voice" });
  assert.equal(menu.tagName, "SELECT");
  assert.equal(menu.id, "kit-voice");
});

test("card and tag", () => {
  const box = card({ id: "kit-card" });
  assert.equal(box.tagName, "DIV");
  assert.equal(box.id, "kit-card");
  assert.equal(card().id, "");
  const tones = ["neutral", "accent", "ok", "bad"].map((tone) => tag("level 9 of 20", tone));
  assert.ok(tones.every((node) => node.tagName === "SPAN" && node.textContent === "level 9 of 20"));
  assert.equal(new Set(tones.map((node) => node.className)).size, 4);
  assert.equal(tag("plain").className, tones[0].className);
  assert.throws(() => tag("x", "nope"), /nope/);
});

test("levelBar fills to level x 5 % with its translated text, and set() updates it", () => {
  const bar = levelBar(7);
  const [track, label] = elements(bar.node);
  const [fill] = elements(track);
  assert.equal(fill.style.width, "35%");
  assert.equal(label.textContent, "level 7/20");
  bar.set(20);
  assert.equal(fill.style.width, "100%");
  assert.equal(label.textContent, "level 20/20");
});

test("affectionBar: hidden until it has affection, then a meter coloured by its tone", () => {
  const bar = affectionBar();
  assert.ok(bar.node.classList.contains("hidden"));
  assert.equal(bar.node.getAttribute("role"), "meter");
  assert.equal(bar.node.getAttribute("aria-label"), "Companion affection");
  bar.set({ affection: 160, affection_max: 200, mood: { id: "in_sync", tone: "rose" } });
  assert.ok(!bar.node.classList.contains("hidden"));
  assert.equal(bar.node.dataset.tone, "rose");
  assert.equal(bar.node.getAttribute("aria-valuenow"), "160");
  assert.equal(bar.node.getAttribute("aria-valuemax"), "200");
  const [label, track] = elements(bar.node);
  assert.equal(label.textContent, en["standing.affection"].replace("{value}", "160").replace("{max}", "200"));
  assert.equal(elements(track)[0].style.width, "80%");
  bar.set({ affection: null });
  assert.ok(bar.node.classList.contains("hidden"));
});

// --- The bottom sheet and the collapsible panel ---

// An event as the browser would send it, with its extra fields (key, shiftKey, clientY…), dispatched on `target`.
function send(target, type, fields = {}) {
  const event = Object.assign(new FakeEvent(type, { bubbles: true }), fields);
  target.dispatchEvent(event);
  return event;
}

// A sheet in the document holding a field and a button, its parts, and an opener button outside it.
function sampleSheet() {
  const closes = [];
  const sheet = createSheet({ label: "Feedback", onClose: () => closes.push(true) });
  const input = textInput({ id: "kit-sheet-input" });
  const action = button({ label: "Listen" });
  sheet.body.append(input, action);
  const opener = button({ label: "Open" });
  document.body.append(opener, sheet.node);
  const [backdrop, panel] = elements(sheet.node);
  const [grip] = elements(panel);
  const closeButton = sheet.node.querySelector("button");
  return { sheet, closes, input, action, opener, backdrop, panel, grip, closeButton };
}

function cleanUp(...nodes) {
  for (const node of nodes) node.remove();
}

test("shouldDismiss: a drag down of 80 px or more closes the sheet; less, or upward, does not", () => {
  assert.equal(CLOSE_DISTANCE_PX, 80);
  assert.equal(shouldDismiss(79), false);
  assert.equal(shouldDismiss(80), true);
  assert.equal(shouldDismiss(-200), false);
  assert.equal(shouldDismiss(0), false);
  assert.equal(shouldDismiss(500), true);
});

test("nextFocusIndex cycles both ways, starts at an end from outside the list, and is -1 without elements", () => {
  assert.equal(nextFocusIndex(3, 2, false), 0);
  assert.equal(nextFocusIndex(3, 0, true), 2);
  assert.equal(nextFocusIndex(0, 0, false), -1);
  assert.equal(nextFocusIndex(0, -1, true), -1);
  assert.equal(nextFocusIndex(3, 0, false), 1);
  assert.equal(nextFocusIndex(3, 2, true), 1);
  assert.equal(nextFocusIndex(1, 0, false), 0);
  assert.equal(nextFocusIndex(1, 0, true), 0);
  assert.equal(nextFocusIndex(3, -1, false), 0);
  assert.equal(nextFocusIndex(3, -1, true), 2);
});

test("createSheet: a hidden, labelled modal dialog with its close button, its body and a backdrop", () => {
  const { sheet, panel, backdrop, closeButton } = sampleSheet();
  assert.equal(sheet.node.getAttribute("role"), "dialog");
  assert.equal(sheet.node.getAttribute("aria-modal"), "true");
  assert.equal(sheet.node.getAttribute("aria-label"), "Feedback");
  assert.equal(sheet.node.hidden, true);
  assert.equal(sheet.isOpen(), false);
  assert.ok(elements(panel).includes(sheet.body));
  assert.equal(elements(backdrop).length, 0);
  assert.equal(closeButton.getAttribute("aria-label"), en["components.close"]);
  cleanUp(sheet.node);
});

test("open(opener) shows the sheet, focuses its first control and locks the page scroll; close() undoes it", () => {
  const { sheet, closes, opener, closeButton } = sampleSheet();
  const page = document.documentElement;
  const scroll = page.style.overflow;
  opener.focus();
  sheet.open(opener);
  assert.equal(sheet.isOpen(), true);
  assert.equal(sheet.node.hidden, false);
  assert.equal(document.activeElement, closeButton);
  assert.equal(page.style.overflow, "hidden");
  sheet.open(opener); // already open: nothing changes
  assert.equal(document.activeElement, closeButton);
  sheet.close();
  assert.equal(sheet.isOpen(), false);
  assert.equal(sheet.node.hidden, true);
  assert.equal(page.style.overflow, scroll);
  assert.equal(document.activeElement, opener);
  assert.equal(closes.length, 1);
  sheet.close(); // already closed: onClose does not run again
  assert.equal(closes.length, 1);
  cleanUp(opener, sheet.node);
});

test("the first focus inside the sheet does not scroll; the focus going back to the opener may", () => {
  const { sheet, opener, closeButton } = sampleSheet();
  const calls = [];
  for (const [name, target] of [["close", closeButton], ["opener", opener]]) {
    const focus = target.focus;
    target.focus = function (options) {
      calls.push([name, options]);
      return focus.call(this, options);
    };
  }
  sheet.open(opener);
  sheet.close();
  assert.deepEqual(calls, [["close", { preventScroll: true }], ["opener", undefined]]);
  cleanUp(opener, sheet.node);
});

test("a page already locked keeps exactly its inline overflow and padding after the sheet closes", () => {
  const { sheet, opener } = sampleSheet();
  const page = document.documentElement;
  page.style.overflow = "clip";
  page.style.paddingRight = "4px";
  sheet.open(opener);
  assert.equal(page.style.overflow, "hidden");
  assert.equal(page.style.paddingRight, "4px"); // no scrollbar to make up for
  sheet.close();
  assert.equal(page.style.overflow, "clip");
  assert.equal(page.style.paddingRight, "4px");
  page.style.overflow = "";
  page.style.paddingRight = "";
  cleanUp(opener, sheet.node);
});

test("hiding the page's scrollbar adds its width to the page's padding, so nothing behind moves", () => {
  const { sheet, opener } = sampleSheet();
  const page = document.documentElement;
  const width = page.clientWidth;
  page.clientWidth = window.innerWidth - 17; // a 17 px scrollbar
  sheet.open(opener);
  assert.equal(page.style.paddingRight, "17px");
  sheet.close();
  assert.equal(page.style.paddingRight, "");
  page.style.paddingRight = "4px";
  sheet.open(opener);
  assert.equal(page.style.paddingRight, "21px");
  sheet.close();
  assert.equal(page.style.paddingRight, "4px");
  page.style.paddingRight = "";
  page.clientWidth = width;
  cleanUp(opener, sheet.node);
});

test("a body that scrolls with nothing to Tab to inside is a Tab stop; otherwise it is not", () => {
  const sheet = createSheet({ label: "Long text" });
  const text = document.createElement("p");
  text.textContent = "A long text.";
  sheet.body.append(text);
  const opener = button({ label: "Open" });
  document.body.append(opener, sheet.node);
  const closeButton = sheet.node.querySelector("button");
  const tab = () => send(document.activeElement, "keydown", { key: "Tab" });
  Object.assign(sheet.body, { scrollHeight: 900, clientHeight: 300 });
  sheet.open(opener);
  assert.equal(sheet.body.getAttribute("tabindex"), "0");
  tab();
  assert.equal(document.activeElement, sheet.body);
  tab();
  assert.equal(document.activeElement, closeButton);
  const inside = button({ label: "Listen" }); // a control inside: the arrows scroll the body from it
  sheet.body.append(inside);
  tab();
  assert.equal(document.activeElement, inside);
  assert.equal(sheet.body.getAttribute("tabindex"), null);
  inside.remove();
  Object.assign(sheet.body, { scrollHeight: 300 }); // it no longer scrolls
  tab();
  assert.equal(document.activeElement, closeButton);
  assert.equal(sheet.body.getAttribute("tabindex"), null);
  sheet.close();
  cleanUp(opener, sheet.node);
});

test("Tab and Shift+Tab cycle through the sheet's controls and never leave it", () => {
  const { sheet, opener, input, action, closeButton } = sampleSheet();
  sheet.open(opener);
  const tab = (shiftKey = false) => send(document.activeElement, "keydown", { key: "Tab", shiftKey });
  assert.equal(tab().defaultPrevented, true);
  assert.equal(document.activeElement, input);
  tab();
  assert.equal(document.activeElement, action);
  tab();
  assert.equal(document.activeElement, closeButton);
  tab(true);
  assert.equal(document.activeElement, action);
  opener.focus(); // focus outside the sheet: Tab brings it back to the first control, Shift+Tab to the last
  tab();
  assert.equal(document.activeElement, closeButton);
  opener.focus();
  tab(true);
  assert.equal(document.activeElement, action);
  action.disabled = true; // a disabled control is skipped
  closeButton.focus();
  tab(true);
  assert.equal(document.activeElement, input);
  sheet.close();
  cleanUp(opener, sheet.node);
});

test("Escape, a tap on the backdrop and the close button each close the sheet once and return the focus", () => {
  const { sheet, closes, opener, backdrop, closeButton, input } = sampleSheet();
  const ways = [
    () => send(input, "keydown", { key: "Escape" }),
    () => backdrop.click(),
    () => closeButton.click(),
  ];
  for (const [i, closeIt] of ways.entries()) {
    sheet.open(opener);
    input.focus();
    closeIt();
    assert.equal(sheet.isOpen(), false, `way ${i}`);
    assert.equal(document.activeElement, opener, `way ${i}`);
    assert.equal(closes.length, i + 1, `way ${i}`);
  }
  send(input, "keydown", { key: "Escape" }); // closed: its keys do nothing
  assert.equal(closes.length, ways.length);
  cleanUp(opener, sheet.node);
});

test("a tap inside the sheet and other keys leave it open", () => {
  const { sheet, closes, opener, panel, input } = sampleSheet();
  sheet.open(opener);
  panel.click();
  sheet.body.click();
  send(input, "keydown", { key: "a" });
  send(input, "keydown", { key: "Escape", defaultPrevented: true }); // a control inside already used its Escape
  assert.equal(sheet.isOpen(), true);
  assert.equal(closes.length, 0);
  sheet.close();
  cleanUp(opener, sheet.node);
});

test("dragging the top bar down moves the sheet and, past 80 px, closes it; upward it does not move", () => {
  const { sheet, closes, opener, panel, grip, closeButton } = sampleSheet();
  sheet.open(opener);
  const drag = (from, to, target = grip) => {
    send(target, "pointerdown", { pointerId: 1, button: 0, clientY: from });
    send(target, "pointermove", { pointerId: 1, clientY: to });
  };
  drag(300, 350);
  assert.equal(panel.style.transform, "translateY(50px)");
  send(grip, "pointerup", { pointerId: 1, clientY: 350 });
  assert.equal(sheet.isOpen(), true); // 50 px: it springs back
  assert.equal(panel.style.transform, "");
  drag(300, 100);
  assert.equal(panel.style.transform, "translateY(0px)");
  send(grip, "pointerup", { pointerId: 1, clientY: 100 });
  assert.equal(sheet.isOpen(), true);
  drag(300, 420);
  send(grip, "pointercancel", { pointerId: 1, clientY: 420 }); // a cancelled drag never closes
  assert.equal(sheet.isOpen(), true);
  assert.equal(panel.style.transform, "");
  drag(300, 400, closeButton); // a drag that starts on a button does not move the sheet
  assert.equal(panel.style.transform, "");
  send(closeButton, "pointerup", { pointerId: 1, clientY: 400 });
  assert.equal(sheet.isOpen(), true);
  drag(300, 380);
  send(grip, "pointerup", { pointerId: 1, clientY: 380 });
  assert.equal(sheet.isOpen(), false);
  assert.equal(panel.style.transform, "");
  assert.equal(document.activeElement, opener);
  assert.equal(closes.length, 1);
  cleanUp(opener, sheet.node);
});

test("without an opener, or when it left the page, the focus goes back to what had it before", () => {
  const { sheet, opener, input } = sampleSheet();
  const other = button({ label: "Elsewhere" });
  document.body.append(other);
  other.focus();
  sheet.open();
  input.focus();
  sheet.close();
  assert.equal(document.activeElement, other);
  sheet.open(opener);
  opener.remove();
  sheet.close();
  assert.equal(document.activeElement, other);
  cleanUp(other, sheet.node);
});

test("createCollapsible: a button with aria-expanded and aria-controls that shows and hides its body", () => {
  const toggles = [];
  const panel = createCollapsible({ title: "Story help", onToggle: (open) => toggles.push(open) });
  const toggle = panel.node.querySelector("button");
  assert.equal(toggle.type, "button");
  assert.equal(panel.node.getAttribute("role"), null);
  assert.equal(toggle.textContent, "Story help");
  assert.match(panel.body.id, /^collapsible-\d+$/);
  assert.equal(toggle.getAttribute("aria-controls"), panel.body.id);
  assert.equal(toggle.getAttribute("aria-expanded"), "true");
  assert.equal(panel.isOpen(), true);
  assert.equal(panel.body.hidden, false);
  toggle.click();
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(panel.body.hidden, true);
  assert.equal(panel.isOpen(), false);
  toggle.click();
  assert.equal(panel.body.hidden, false);
  assert.deepEqual(toggles, [false, true]);
  panel.setOpen(false); // from code: onToggle is only for the user's clicks
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(panel.body.hidden, true);
  assert.deepEqual(toggles, [false, true]);
  panel.setTitle("Lesson card");
  assert.equal(toggle.textContent, "Lesson card");
});

test("createCollapsible can start closed, and each body gets its own id", () => {
  const closed = createCollapsible({ title: "Closed", open: false });
  const toggle = closed.node.querySelector("button");
  assert.equal(closed.isOpen(), false);
  assert.equal(toggle.getAttribute("aria-expanded"), "false");
  assert.equal(closed.body.hidden, true);
  toggle.click(); // without onToggle
  assert.equal(closed.isOpen(), true);
  assert.notEqual(createCollapsible({ title: "Other" }).body.id, closed.body.id);
});
