import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { WEB, ownModules } from "./own-modules.mjs";

const name = (path) => relative(WEB, path).replaceAll("\\", "/");

// Spanish letters and marks: the interface texts live in web/locales/ (not scanned) and the comments are in English.
const SPANISH = /[áéíóúñ¿¡ÁÉÍÓÚÑ]/;

test("no own module nor the page contains Spanish characters", () => {
  const files = [...ownModules(), join(WEB, "index.html")];
  const bad = files.flatMap((path) => readFileSync(path, "utf8").split("\n")
    .flatMap((line, index) => (SPANISH.test(line) ? [`${name(path)}:${index + 1}`] : [])));
  assert.deepEqual(bad, []);
});

test("own modules never import through /static/", () => {
  const bad = ownModules().filter((path) => /from\s*["']\/static\/|import\(\s*["']\/static\//.test(readFileSync(path, "utf8")));
  assert.deepEqual(bad.map(name), []);
});

test("no HTML injection APIs", () => {
  const bad = ownModules().filter((path) => /\b(innerHTML|outerHTML|insertAdjacentHTML)\b|document\.write/.test(readFileSync(path, "utf8")));
  assert.deepEqual(bad.map(name), []);
});
