import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createTranslator } from "../../web/i18n.js";
import { canRebuild, docLabel, moveClass, routeSummary, startStep } from "../../web/screens/route.js";

const locale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const english = locale("en");
const t = createTranslator("es", locale("es"), english);
const tEn = createTranslator("en", english);

test("the route's summary, in Spanish and in English", () => {
  assert.equal(routeSummary({ passed: 3, total: 12 }, t), "3 de 12 superadas");
  assert.equal(routeSummary({ passed: 0, total: 0 }, t), "sin clases todavía");
  assert.equal(routeSummary({ passed: 3, total: 12 }, tEn), "3 of 12 passed");
  assert.equal(routeSummary({ passed: 0, total: 0 }, tEn), "no classes yet");
});

test("moving a class", () => {
  assert.deepEqual(moveClass([1, 2, 3], 2, -1), [2, 1, 3]);
  assert.deepEqual(moveClass([1, 2, 3], 2, 1), [1, 3, 2]);
  assert.deepEqual(moveClass([1, 2, 3], 1, -1), [1, 2, 3]); // already the first
  assert.deepEqual(moveClass([1, 2, 3], 3, 1), [1, 2, 3]); // already the last
  assert.deepEqual(moveClass([1, 2, 3], 9, 1), [1, 2, 3]); // not there
});

test("moving a class leaves the original list as it was", () => {
  const ids = [1, 2, 3];
  moveClass(ids, 2, -1);
  assert.deepEqual(ids, [1, 2, 3]);
});

test("the label of an official page", () => {
  assert.equal(docLabel("https://docs.nestjs.com/guards"), "docs.nestjs.com/guards");
  assert.equal(docLabel("https://docs.nestjs.com/"), "docs.nestjs.com");
  assert.equal(docLabel("not an address"), "not an address");
});

test("a course in start launches its next step by itself only if it was just created in this page", () => {
  assert.equal(startStep({ busy: false, created: true, launched: false }), "launch");
  // Already in start when the screen loaded (after a failure and a reload): it spends nothing without a click.
  assert.equal(startStep({ busy: false, created: false, launched: false }), "continue");
  assert.equal(startStep({ busy: false, created: true, launched: true }), "retry"); // launched here and failed
  assert.equal(startStep({ busy: false, created: false, launched: true }), "retry"); // "Continue" and failed
  assert.equal(startStep({ busy: true, created: true, launched: false }), "wait");
  assert.equal(startStep({ busy: true, created: false, launched: true }), "wait");
});

test("another route is only proposed while everything is still pending", () => {
  assert.equal(canRebuild({ classes: [{ status: "pending" }] }), true);
  assert.equal(canRebuild({ classes: [{ status: "pending" }, { status: "ready" }] }), false);
  assert.equal(canRebuild({ classes: [] }), true); // with no classes another route can be proposed too
});
