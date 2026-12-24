// The pure helpers of the class panel (web/session/class-view.js): the label of where he is, keeping a section inside
// the class, how many parts the instructor says in each one and how far the middle of the chat column scrolls to show the newest
// line. The panel itself is checked with the whole page (page.test.mjs); the fake page has no layout, so the scrolling
// itself is checked in a real Chrome (scripts/browser-checks/class-session-check.mjs).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createTranslator } from "../../web/i18n.js";
import { APP_POLL_MS, clampSection, isLocalAppUrl, partsOf, scrollToShow, sectionLabel } from "../../web/session/class-view.js";

const locale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const english = locale("en");
const t = createTranslator("es", locale("es"), english);
const tEn = createTranslator("en", english);

// A class event with three sections (the activity is section 3).
const EVENT = { sections: [{ parts: 3 }, { parts: 1 }, { parts: 2 }] };

test("the label of a section counts from 1, and the one after the last is the activity", () => {
  assert.equal(sectionLabel(tEn, 0, 3), "Section 1 of 3");
  assert.equal(sectionLabel(tEn, 2, 3), "Section 3 of 3");
  assert.equal(sectionLabel(tEn, 3, 3), "Activity");
  assert.equal(sectionLabel(t, 1, 3), "Sección 2 de 3");
  assert.equal(sectionLabel(t, 3, 3), "Actividad");
});

test("a section is kept between the first and the activity", () => {
  assert.equal(clampSection(-1, 3), 0);
  assert.equal(clampSection(9, 3), 3);
  assert.equal(clampSection(0, 3), 0);
  assert.equal(clampSection(2, 3), 2);
  assert.equal(clampSection(3, 3), 3); // the activity
  assert.equal(clampSection(Number.NaN, 3), 0);
  assert.equal(clampSection(1.5, 3), 0);
  assert.equal(clampSection(1, 0), 0); // a class without sections: only its activity
});

test("the parts of a section are its own; the activity has one", () => {
  assert.equal(partsOf(EVENT, 0), 3);
  assert.equal(partsOf(EVENT, 1), 1);
  assert.equal(partsOf(EVENT, 2), 2);
  assert.equal(partsOf(EVENT, 3), 1);
});

test("the app is asked for every 2 seconds, and only an address on this computer is a link", () => {
  assert.equal(APP_POLL_MS, 2000);
  for (const url of ["http://localhost:3100", "http://127.0.0.1:3100"]) assert.equal(isLocalAppUrl(url), true, url);
  for (const url of ["https://localhost:3100", "http://localhost", "http://example.com:3100", "javascript:alert(1)",
    "http://localhost:3100/../x", "http://localhost.evil.com:3100", null, undefined, 3100]) {
    assert.equal(isLocalAppUrl(url), false, String(url));
  }
});

test("a section with a broken count of parts still has its introduction", () => {
  const broken = { sections: [{ parts: 0 }, { parts: "2" }, {}, { parts: 2.5 }] };
  for (const section of [0, 1, 2, 3]) assert.equal(partsOf(broken, section), 1, `section ${section}`);
});

test("the middle scrolls just enough to show the newest line whole, or its top if it is taller than the view", () => {
  const view = { top: 100, bottom: 400 }; // 300 px tall
  assert.equal(scrollToShow(view, { top: 150, bottom: 250 }), 0, "already whole in view");
  assert.equal(scrollToShow(view, { top: 380, bottom: 460 }), 60, "below: its bottom to the view's bottom");
  assert.equal(scrollToShow(view, { top: 500, bottom: 560 }), 160, "far below");
  assert.equal(scrollToShow(view, { top: 40, bottom: 90 }), -60, "above: its top to the view's top");
  assert.equal(scrollToShow(view, { top: 350, bottom: 700 }), 250, "taller than the view: its top to the view's top");
  assert.equal(scrollToShow(view, { top: 100, bottom: 400 }), 0, "exactly the view");
});
