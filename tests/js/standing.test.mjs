import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createTranslator } from "../../web/i18n.js";
import { affectionMeter, awayLine, days, relationLines, standingLine } from "../../web/companion/standing.js";

const locale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const english = locale("en");
const t = createTranslator("es", locale("es"), english);
const tEn = createTranslator("en", english);

test("days, singular and plural", () => {
  assert.equal(days(1, t), "1 día");
  assert.equal(days(3, t), "3 días");
});

test("standingLine with mood and relationship", () => {
  const data = { streak: 3, mood: { label: "cariñosa" }, stage: { label: "amigos" } };
  assert.equal(standingLine(data, t), "🔥 Racha: 3 días · Ánimo: cariñosa · Relación: amigos");
});

test("standingLine without mood or relationship gives only the streak", () => {
  assert.equal(standingLine({ streak: 0, mood: null, stage: null }, t), "🔥 Racha: 0 días");
});

test("awayLine", () => {
  assert.equal(awayLine({ days_away: 0 }, t), "");
  assert.equal(awayLine({ days_away: 1 }, t), "Llevas 1 día sin practicar");
  assert.equal(awayLine({ days_away: 2 }, t), "Llevas 2 días sin practicar");
});

test("affectionMeter gives the value, the text and the tone of the bar", () => {
  assert.deepEqual(affectionMeter({ affection: 80, mood: { id: "enthusiastic", tone: "coral" } }, t),
    { value: 80, max: 100, percent: 80, label: "❤ Afecto: 80/100", tone: "coral" });
});

test("affectionMeter clamps to 0-100, rounds, and without a tone uses amber", () => {
  assert.equal(affectionMeter({ affection: 120, mood: { id: "enthusiastic", tone: "coral" } }, t).value, 100);
  assert.equal(affectionMeter({ affection: -5, mood: { id: "rusty", tone: "cool" } }, t).value, 0);
  assert.equal(affectionMeter({ affection: 72.4 }, t).value, 72);
  assert.equal(affectionMeter({ affection: 50 }, t).tone, "amber");
  assert.equal(affectionMeter({ affection: 50, mood: { id: "friendly" } }, t).tone, "amber");
});

test("affectionMeter without affection (broken character.yaml) is null", () => {
  assert.equal(affectionMeter({ affection: null, mood: null }, t), null);
  assert.equal(affectionMeter({}, t), null);
});

test("affectionMeter over the server's maximum", () => {
  assert.deepEqual(affectionMeter({ affection: 150, affection_max: 200, mood: { id: "in_sync", tone: "rose" } }, t),
    { value: 150, max: 200, percent: 75, label: "❤ Afecto: 150/200", tone: "rose" });
  assert.equal(affectionMeter({ affection: 250, affection_max: 200 }, t).value, 200);
});

test("relationLines with the relationship from conversations and the one from affection", () => {
  const base = { conversations: 11, next_at: 20, by_affection: false, base_label: "amigos", affection_from: null };
  assert.deepEqual(relationLines({ stage: { label: "amigos", ...base } }, t),
    ["Conversaciones: 11 (la siguiente etapa, a las 20)"]);
  assert.deepEqual(relationLines({ stage: { ...base, label: "novios", by_affection: true, affection_from: 150 } }, t),
    ["Conversaciones: 11 (la siguiente etapa, a las 20)",
     "Novios mientras el afecto siga en 150 o más (por conversaciones: amigos)"]);
  assert.deepEqual(relationLines({ stage: { ...base, next_at: null } }, t),
    ["Conversaciones: 11 (ya es la última etapa)"]);
  assert.deepEqual(relationLines({ stage: null }, t), []);
});

test("the same texts in English (the labels from the server stay as they come)", () => {
  assert.equal(days(1, tEn), "1 day");
  assert.equal(standingLine({ streak: 3, mood: { label: "cariñosa" }, stage: { label: "amigos" } }, tEn),
    "🔥 Streak: 3 days · Mood: cariñosa · Relationship: amigos");
  assert.equal(awayLine({ days_away: 1 }, tEn), "You haven't practiced in 1 day");
  assert.equal(affectionMeter({ affection: 80 }, tEn).label, "❤ Affection: 80/100");
  const stage = { label: "novios", conversations: 11, next_at: null, by_affection: true, base_label: "amigos",
    affection_from: 150 };
  assert.deepEqual(relationLines({ stage }, tEn),
    ["Conversations: 11 (this is the last stage)",
     "Novios while affection stays at 150 or more (by conversations: amigos)"]);
});
