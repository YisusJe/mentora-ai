// The screens build their own DOM, so an id that is looked up but never created only fails at run time ($() → null),
// and only on the path that reaches it. Every id looked up with $("…") or getElementById("…") must be assigned
// somewhere with `.id = "…"` (the convention: ids are always assigned with a literal), be given as a literal option
// to a component of web/components/ (`iconButton({ icon: "user", id: "profile-btn" })`, which assigns it), or be in
// the skeleton page.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { WEB, ownModules } from "./own-modules.mjs";

const LOOKUP = /(?:\$|\bgetElementById)\(\s*["']([^"']+)["']\s*\)/g;
const ASSIGNMENT = /\.id\s*=\s*["']([^"']+)["']/g;
const HTML_ID = /\sid="([^"]+)"/g;
const NAMED_IMPORT = /\bimport\s*\{([^}]*)\}\s*from\s*["']([^"']+)["']/g;
const COMPONENTS = join(WEB, "components");

// The local names of what the module at `path` imports from web/components/ (`b as c` → c).
function componentNames(path, code) {
  const names = [];
  for (const [, list, from] of code.matchAll(NAMED_IMPORT)) {
    if (!from.startsWith(".") || relative(COMPONENTS, resolve(dirname(path), from)).startsWith("..")) continue;
    for (const part of list.split(",")) {
      const local = part.trim().split(/\s+as\s+/).pop();
      if (local) names.push(local);
    }
  }
  return names;
}

// The ids given as `id: "…"` in the options object a call to one of `names` opens with, before any nested brace (a
// function body there ends the search).
function optionIds(code, names) {
  if (names.length === 0) return [];
  const callee = names.map((name) => name.replaceAll("$", "\\$")).join("|");
  const call = new RegExp(`(?<![\\w$.])(?:${callee})\\(\\s*\\{[^{}]*?\\bid:\\s*["']([^"']+)["']`, "g");
  return [...code.matchAll(call)].map((m) => m[1]);
}

const sources = ownModules().map((path) => ({
  path,
  file: relative(WEB, path).replaceAll("\\", "/"),
  code: readFileSync(path, "utf8"),
}));
const page = readFileSync(join(WEB, "index.html"), "utf8");
const lookups = sources.flatMap(({ file, code }) => [...code.matchAll(LOOKUP)].map((m) => ({ file, id: m[1] })));
const assigned = new Set([
  ...sources.flatMap(({ code }) => [...code.matchAll(ASSIGNMENT)].map((m) => m[1])),
  ...sources.flatMap(({ path, code }) => optionIds(code, componentNames(path, code))),
  ...[...page.matchAll(HTML_ID)].map((m) => m[1]),
]);

test("every id looked up is assigned somewhere", () => {
  const missing = lookups.filter(({ id }) => !assigned.has(id)).map(({ file, id }) => `${file}: ${id}`);
  assert.deepEqual([...new Set(missing)].sort(), []);
});

test("the scan sees the lookups and the assignments", () => {
  assert.ok(lookups.length >= 30, `${lookups.length} lookups`);
  const looked = new Set(lookups.map(({ id }) => id));
  for (const known of ["end-btn", "setup", "companion-pane"]) assert.ok(looked.has(known), known);
  assert.ok("x.id = 'a'; y.id === \"b\";".match(ASSIGNMENT).length === 1);
  assert.deepEqual([..."$(\"a\") getElementById('b') $(id) `${x}`".matchAll(LOOKUP)].map((m) => m[1]), ["a", "b"]);
});

test("only a component's options count as an assignment", () => {
  const module = join(WEB, "screens", "sample.js");
  const code = 'import { iconButton, button as action } from "../components/button.js";\n'
    + 'import { postJson } from "../ui.js";\n'
    + 'iconButton({ icon: "user", label: t("a.b"), id: "profile-btn" }); action({ label: "Go", id: "go-btn" });\n'
    + 'postJson({ id: "x" }); JSON.stringify({ id: "y" }); data = { id: "normal" }; iconButton(a, { id: "later" });\n'
    + 'iconButton({ onClick: () => { go(); }, id: "after-body" }); my.iconButton({ id: "method" });';
  assert.deepEqual(componentNames(module, code), ["iconButton", "action"]);
  assert.deepEqual(optionIds(code, componentNames(module, code)), ["profile-btn", "go-btn"]);
  // the same calls in a module that imports no component assign nothing
  assert.deepEqual(optionIds(code, componentNames(module, code.replace(/^import \{ iconButton.*\n/, ""))), []);
});
