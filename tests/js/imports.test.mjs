import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, relative, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { WEB, ownModules } from "./own-modules.mjs";

const rel = (path) => relative(WEB, path).replaceAll("\\", "/");

// Static specifiers of a module (dynamic import() is not executed at load, so it is ignored).
function staticSpecifiers(source) {
  const re = /^\s*(?:import|export)\b[^;]*?from\s*["']([^"']+)["']|^\s*import\s*["']([^"']+)["']/gm;
  return [...source.matchAll(re)].map((m) => m[1] ?? m[2]);
}

// three and @pixiv/ come from the browser import map, which Node does not have.
function needsImportMap(path, seen = new Set()) {
  if (seen.has(path)) return false;
  seen.add(path);
  return staticSpecifiers(readFileSync(path, "utf8")).some((spec) => {
    if (/^(three|@pixiv\/)/.test(spec)) return true;
    return spec.startsWith(".") && needsImportMap(resolve(dirname(path), spec), seen);
  });
}

const candidates = ownModules().filter((path) => rel(path) !== "app.js" && !needsImportMap(path));

for (const path of candidates) {
  test(`${rel(path)} imports without throwing`, async () => {
    await assert.doesNotReject(import(pathToFileURL(path).href));
  });
}

test("there are modules to check", () => {
  assert.ok(candidates.length >= 8);
});
