import { test } from "node:test";
import assert from "node:assert/strict";
import { changeWindow, transcriptChanges, wordKey } from "../../web/session/diff.js";

test("wordKey como word_key", () => {
  assert.equal(wordKey("¡Hola!"), "hola");
  assert.equal(wordKey("now,"), "now");
  assert.equal(wordKey("—"), "");
});

test("una palabra cambiada", () => {
  assert.deepEqual(transcriptChanges(["eggs", "with", "red"], "eggs with bread"),
    [{ heardStart: 2, heardEnd: 3, meantStart: 2, meantEnd: 3, heard: "red", meant: "bread" }]);
});

test("mayúsculas y puntuación no cuentan", () => {
  assert.deepEqual(transcriptChanges(["eggs", "with", "red"], "Eggs, with red."), []);
});

test("quitada y añadida", () => {
  assert.deepEqual(transcriptChanges(["uh", "eggs", "red"], "eggs with red"), [
    { heardStart: 0, heardEnd: 1, meantStart: 0, meantEnd: 0, heard: "uh", meant: "" },
    { heardStart: 2, heardEnd: 2, meantStart: 1, meantEnd: 2, heard: "", meant: "with" },
  ]);
});

test("ventanas", () => {
  const words = [{ start: 0, end: 0.4 }, { start: 0.5, end: 0.9 }];
  assert.deepEqual(changeWindow(words, { heardStart: 1, heardEnd: 2 }), { start: 0.5, end: 0.9 });
  assert.deepEqual(changeWindow(words, { heardStart: 1, heardEnd: 1 }), { start: 0.4, end: 0.5 });
  assert.deepEqual(changeWindow(words, { heardStart: 0, heardEnd: 0 }), { start: 0, end: 0 });
  assert.deepEqual(changeWindow(words, { heardStart: 2, heardEnd: 2 }), { start: 0.9, end: 0.9 });
});

test("la puntuación suelta no es un cambio: se pega a su vecina", () => {
  assert.deepEqual(transcriptChanges(["eggs", "with", "red"], "eggs with red ."), []);
  assert.deepEqual(transcriptChanges(["eggs", "red", "bread"], "¿ eggs red , bread"), []);
  assert.deepEqual(transcriptChanges(["eggs", "with", "red"], "eggs with bread ."),
    [{ heardStart: 2, heardEnd: 3, meantStart: 2, meantEnd: 3, heard: "red", meant: "bread." }]);
});

test("una palabra de Whisper sin letras no entra en la comparación", () => {
  assert.deepEqual(transcriptChanges(["eggs", "—", "red"], "eggs red"), []);
  // Las posiciones de lo oído son las de Whisper (con «—»); las de lo corregido, las de sus palabras («eggs—»).
  assert.deepEqual(transcriptChanges(["eggs", "—", "red"], "eggs — bread"),
    [{ heardStart: 2, heardEnd: 3, meantStart: 1, meantEnd: 2, heard: "red", meant: "bread" }]);
  // Añadida: el hueco justo antes de la siguiente que cuenta, como el servidor.
  const [added] = transcriptChanges(["eggs", "—", "red"], "eggs — with red");
  assert.deepEqual(added, { heardStart: 2, heardEnd: 2, meantStart: 1, meantEnd: 2, heard: "", meant: "with" });
  const words = [{ start: 0, end: 0.4 }, { start: 0.5, end: 0.9 }, { start: 1, end: 1.4 }];
  assert.deepEqual(changeWindow(words, added), { start: 0.9, end: 1 });
});

test("un texto solo de puntuación sí es un cambio", () => {
  assert.deepEqual(transcriptChanges(["eggs"], "."),
    [{ heardStart: 0, heardEnd: 1, meantStart: 0, meantEnd: 1, heard: "eggs", meant: "." }]);
});
