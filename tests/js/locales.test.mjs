import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import { WEB, ownModules } from "./own-modules.mjs";

const DIR = join(WEB, "locales");
const readJson = (name) => JSON.parse(readFileSync(join(DIR, name), "utf8"));
const files = readdirSync(DIR).filter((n) => n.endsWith(".json") && n !== "index.json");
const english = readJson("en.json");
const sources = ownModules().map((path) => readFileSync(path, "utf8"));

test("index.json names exactly the locale files", () => {
  const codes = readJson("index.json").map((entry) => `${entry.code}.json`).sort();
  assert.deepEqual(codes, [...files].sort());
});

test("every locale has the same keys as en.json", () => {
  const expected = Object.keys(english).sort();
  for (const name of files) assert.deepEqual(Object.keys(readJson(name)).sort(), expected, name);
});

test("every message is a text or a plural object with an 'other' form", () => {
  for (const name of files) {
    for (const [key, value] of Object.entries(readJson(name))) {
      if (typeof value === "string") continue;
      assert.ok(value !== null && typeof value === "object", `${name}: ${key} is neither a text nor a plural object`);
      assert.equal(typeof value.other, "string", `${name}: ${key}`);
    }
  }
});

test("every key used as t(\"...\") exists in en.json", () => {
  const used = new Set();
  for (const source of sources) for (const m of source.matchAll(/(?<![\w.$])t\(\s*"([^"]+)"/g)) used.add(m[1]);
  for (const key of used) assert.ok(key in english, `missing in en.json: ${key}`);
});

test("every key of en.json appears as a literal in the modules", () => {
  for (const key of Object.keys(english)) {
    assert.ok(sources.some((s) => s.includes(`"${key}"`)), `unused key: ${key}`);
  }
});
