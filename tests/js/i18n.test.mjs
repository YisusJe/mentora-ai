import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createTranslator, pickLocale, setTranslator, t, currentLocale } from "../../web/i18n.js";

const english = JSON.parse(readFileSync(new URL("../../web/locales/en.json", import.meta.url), "utf8"));

test("createTranslator translates, pluralises and falls back", () => {
  const tr = createTranslator("es", { "a.hi": "Hola, {name}", "a.days": { one: "{count} día", other: "{count} días" } },
                              { "a.only_en": "English text" });
  assert.equal(tr("a.hi", { name: "Ana" }), "Hola, Ana");
  assert.equal(tr("a.days", { count: 1 }), "1 día");
  assert.equal(tr("a.days", { count: 3 }), "3 días");
  assert.equal(tr("a.only_en"), "English text");
  assert.equal(tr("a.missing"), "a.missing");
  assert.equal(tr("a.hi"), "Hola, {name}");
  assert.equal(createTranslator("es", { "a.days": { other: "{count} d" } })("a.days", { count: 1 }), "1 d");
  assert.equal(tr("a.days"), "{count} días");
  assert.equal(tr.locale, "es");
});

test("degraded start-up: a locale whose file failed shows the English text of every key", () => {
  const keys = Object.keys(english);
  assert.ok(keys.length > 0, "en.json has keys");
  const tr = createTranslator("fr", {}, english);
  for (const key of keys) {
    const expected = typeof english[key] === "string" ? english[key] : english[key].other;
    assert.equal(tr(key), expected, key);
  }
  assert.equal(tr("standing.days", { count: 1 }), "1 day");
});

test("lookups only see a locale's own keys and parameters", () => {
  const tr = createTranslator("en", { "a.hi": "Hi {name} {toString}" });
  assert.equal(tr("toString"), "toString");
  assert.equal(tr("a.hi", { name: "Ana" }), "Hi Ana {toString}");
});

test("pickLocale prefers the saved language, then the browser, then English", () => {
  assert.equal(pickLocale("es", ["en-US"], ["en", "es"]), "es");
  assert.equal(pickLocale(null, ["es-MX", "en"], ["en", "es"]), "es");
  assert.equal(pickLocale("fr", ["de-DE"], ["en", "es"]), "en");
  assert.equal(pickLocale(null, [], ["en", "es"]), "en");
});

test("the app translator returns the key until one is installed", () => {
  assert.equal(t("a.hi", { name: "Ana" }), "a.hi");
  assert.equal(currentLocale(), "en");
  setTranslator(createTranslator("es", { "a.hi": "Hola, {name}" }));
  assert.equal(t("a.hi", { name: "Ana" }), "Hola, Ana");
  assert.equal(currentLocale(), "es");
});
