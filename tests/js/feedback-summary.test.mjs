// The summary of a turn's feedback (web/session/feedback-summary.js): what its tag counts under the learner's bubble on
// narrow screens, and the text it shows.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { feedbackSummary, summaryText } from "../../web/session/feedback-summary.js";
import { createTranslator, setTranslator } from "../../web/i18n.js";

const readLocale = (name) => JSON.parse(readFileSync(join(WEB, "locales", name), "utf8"));

test("feedbackSummary counts the corrections, the sounds and the warnings, and whether the Coach failed", () => {
  assert.deepEqual(feedbackSummary({ feedback: { corrections: [{}, {}], warnings: [{}] }, pronunciation: { issues: [{}] } }),
                   { corrections: 2, sounds: 1, warnings: 1, failed: false });
  assert.deepEqual(feedbackSummary({ feedback: {}, pronunciation: null }), { corrections: 0, sounds: 0, warnings: 0, failed: false });
  assert.equal(feedbackSummary({ error: "x", raw: "…" }).failed, true);
});

test("feedbackSummary counts what is missing as 0", () => {
  assert.deepEqual(feedbackSummary({ error: "x", raw: "…" }), { corrections: 0, sounds: 0, warnings: 0, failed: true });
  assert.deepEqual(feedbackSummary({ feedback: null, pronunciation: { issues: [{}, {}, {}] } }),
                   { corrections: 0, sounds: 3, warnings: 0, failed: false });
  assert.deepEqual(feedbackSummary({ feedback: { corrections: [], warnings: null }, pronunciation: {} }),
                   { corrections: 0, sounds: 0, warnings: 0, failed: false });
});

test("summaryText: analyzing until the feedback arrives, then the counts with their plurals", () => {
  setTranslator(createTranslator("es", readLocale("es.json")));
  assert.equal(summaryText(null), "Analizando…");
  assert.equal(summaryText({ corrections: 0, sounds: 0, warnings: 0, failed: false }), "Sin correcciones");
  assert.equal(summaryText({ corrections: 2, sounds: 5, warnings: 0, failed: true }), "Feedback no disponible");
  assert.equal(summaryText({ corrections: 1, sounds: 1, warnings: 0, failed: false }), "1 corrección · 1 sonido");
  assert.equal(summaryText({ corrections: 0, sounds: 2, warnings: 0, failed: false }), "0 correcciones · 2 sonidos");
  assert.equal(summaryText({ corrections: 3, sounds: 0, warnings: 1, failed: false }),
    "3 correcciones · 0 sonidos · 1 aviso");
  assert.equal(summaryText({ corrections: 0, sounds: 0, warnings: 2, failed: false }),
    "0 correcciones · 0 sonidos · 2 avisos");

  setTranslator(createTranslator("en", readLocale("en.json")));
  assert.equal(summaryText(null), "Analyzing…");
  assert.equal(summaryText({ corrections: 0, sounds: 0, warnings: 0, failed: false }), "No corrections");
  assert.equal(summaryText({ corrections: 1, sounds: 2, warnings: 1, failed: false }),
    "1 correction · 2 sounds · 1 warning");
  setTranslator(null);
});
