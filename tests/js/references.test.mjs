// Static safety net for moving functions between modules: a module that uses a name exported by another own module
// must import or declare it. A forgotten import otherwise only fails at run time (ReferenceError), and only on the path
// that reaches it. Regex heuristic, not a parser: false positives go in ALLOWED or LOCALS.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { relative } from "node:path";
import { fileURLToPath } from "node:url";
import { ownModules } from "./own-modules.mjs";

const ROOT = fileURLToPath(new URL("../../", import.meta.url));

// Names a module uses bare without importing them, on purpose: each one is a local that shares its name with an export.
const ALLOWED = {
  // initCompanion destructures these locally from the dynamic import() of ../avatar/*.js.
  "web/companion/companion.js": ["createAvatar", "createMotion", "createFace"],
  "web/avatar/motion.js": ["state"], // createMotion's own `let state = "idle"`, the avatar's motion state
  "web/companion/standing.js": ["t"], // translator passed in as a parameter (pure module)
  "web/screens/route.js": ["t"], // the same: routeSummary takes the translator (pure module)
  "web/screens/prep.js": ["t"], // the same: statusLine, prepareLabel and commandLine take the translator (pure module)
  "web/session/class-view.js": ["t"], // the same: sectionLabel takes the translator (pure module)
};

// Locals and parameters named like the base components of web/components/ (a `const button`, an `el(tag, …)`, a
// `(field) =>`), which are not them. Unlike ALLOWED, only their uses that are not calls are excused: a bare call
// `button(…)` in these modules is still flagged unless the module imports the name or declares such a function, so
// a forgotten import of a component is caught when a screen starts using it.
const LOCALS = {
  "web/boot.js": ["field"],
  "web/session/chat.js": ["button"],
  "web/session/recorder.js": ["button"],
  "web/ui.js": ["tag"],
};

const name = (path) => relative(ROOT, path).replaceAll("\\", "/");

const KEYWORDS_BEFORE_REGEX = /\b(?:return|typeof|case|do|else|in|of|void|throw|new|delete|yield|await)$/;

// A `/` starts a regex literal (not a division) after an operator, an opening bracket, a keyword or nothing.
function regexAllowed(code) {
  const before = code.trimEnd();
  return before === "" || /[(,=:[!&|?{};+\-*%<>~^]$/.test(before) || KEYWORDS_BEFORE_REGEX.test(before);
}

function skipQuoted(source, i, quote) {
  for (i += 1; i < source.length; i += 1) {
    if (source[i] === "\\") i += 1;
    else if (source[i] === quote || source[i] === "\n") return i + 1;
  }
  return i;
}

function skipRegex(source, i) {
  let inClass = false;
  for (i += 1; i < source.length && source[i] !== "\n"; i += 1) {
    const c = source[i];
    if (c === "\\") i += 1;
    else if (c === "[") inClass = true;
    else if (c === "]") inClass = false;
    else if (c === "/" && !inClass) {
      i += 1;
      while (/[a-z]/i.test(source[i] ?? "")) i += 1;
      return i;
    }
  }
  return i;
}

// Template text from `i` up to its closing backtick or the next `${`. Returns where code resumes and whether a `${` opened.
function skipTemplateText(source, i) {
  for (; i < source.length; i += 1) {
    if (source[i] === "\\") i += 1;
    else if (source[i] === "`") return { i: i + 1, opened: false };
    else if (source[i] === "$" && source[i + 1] === "{") return { i: i + 2, opened: true };
  }
  return { i, opened: false };
}

// The code without comments, strings and regex literals (each literal becomes ""); a template literal keeps only the
// code of its ${…} expressions.
function stripNoise(source) {
  let out = "";
  let depth = 0; // open braces in code
  const templates = []; // for each open ${…}, the brace depth at which its `}` closes it
  let i = 0;
  const enterTemplate = (from) => {
    const text = skipTemplateText(source, from);
    out += '"" ';
    if (text.opened) templates.push(depth);
    return text.i;
  };
  while (i < source.length) {
    const c = source[i];
    const next = source[i + 1];
    if (c === "/" && next === "/") {
      const end = source.indexOf("\n", i);
      i = end < 0 ? source.length : end;
    } else if (c === "/" && next === "*") {
      const end = source.indexOf("*/", i + 2);
      i = end < 0 ? source.length : end + 2;
      out += " ";
    } else if (c === '"' || c === "'") {
      i = skipQuoted(source, i, c);
      out += '""';
    } else if (c === "`") {
      i = enterTemplate(i + 1);
    } else if (c === "/" && regexAllowed(out)) {
      i = skipRegex(source, i);
      out += '""';
    } else if (c === "}" && templates.length > 0 && templates[templates.length - 1] === depth) {
      templates.pop();
      out += " ";
      i = enterTemplate(i + 1);
    } else {
      if (c === "{") depth += 1;
      else if (c === "}") depth -= 1;
      out += c;
      i += 1;
    }
  }
  return out;
}

const IDENTIFIER = /^[A-Za-z_$][\w$]*$/;

// `a, b as c, d: e, f = 1, ...g` → the local names (b as c → c; d: e → e).
function listNames(list, separator) {
  return list.split(",").map((part) => {
    const local = part.includes(separator) ? part.slice(part.lastIndexOf(separator) + separator.length) : part;
    return local.split("=")[0].replace("...", "").trim();
  }).filter((n) => IDENTIFIER.test(n));
}

// The code without its re-exports (`export { a, b as c } from "…"`): they create no local binding, so a module that
// re-exports a name and also uses it bare must still import it.
function withoutReexports(code) {
  return code.replace(/^export\s*\{[^}]*\}\s*from\s*""\s*;?/gm, " ");
}

// Top-level declarations (no indentation) and imported names.
function declaredNames(code) {
  const names = new Set();
  const add = (list) => { for (const n of list) names.add(n); };
  for (const m of code.matchAll(/^(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function\s*\*?|class)\s*([\w$]+)/gm)) add([m[1]]);
  for (const m of code.matchAll(/^(?:export\s+)?(?:const|let|var)\s+([\w$]+)/gm)) add([m[1]]);
  for (const m of code.matchAll(/^(?:export\s+)?(?:const|let|var)\s*\{([^}]*)\}/gm)) add(listNames(m[1], ":"));
  for (const m of code.matchAll(/^(?:export\s+)?(?:const|let|var)\s*\[([^\]]*)\]/gm)) add(listNames(m[1], ":"));
  for (const m of code.matchAll(/\bimport\s+([^;]*?)\s*from\s*""/g)) {
    const clause = m[1];
    const braces = clause.match(/\{([^}]*)\}/);
    if (braces) add(listNames(braces[1], " as "));
    const star = clause.match(/\*\s*as\s+([\w$]+)/);
    if (star) add([star[1]]);
    const fallback = clause.match(/^([\w$]+)/);
    if (fallback) add([fallback[1]]);
  }
  return names;
}

function exportedNames(code) {
  const names = new Set();
  for (const m of code.matchAll(/^export\s+(?:async\s+)?(?:function\s*\*?|class)\s*([\w$]+)/gm)) names.add(m[1]);
  for (const m of code.matchAll(/^export\s+(?:const|let|var)\s+([\w$]+)/gm)) names.add(m[1]);
  for (const m of code.matchAll(/^export\s*\{([^}]*)\}/gm)) for (const n of listNames(m[1], " as ")) names.add(n);
  return names;
}

const escape = (text) => text.replace(/[$]/g, (c) => `\\${c}`);

// Where `identifier` is used bare: not right after a member dot (a.x, a?.x), nor as an object key (`{ icon: "mic" }`,
// `, icon: x`); a spread (...x), a shorthand property ({ x }) and a ternary branch (a ? x : y) are still uses.
function bareUses(code, identifier) {
  const name = escape(identifier);
  const key = new RegExp(`(?<=[{,]\\s*)${name}\\s*:(?!:)`, "y");
  return [...code.matchAll(new RegExp(`(?<![\\w$])(?<![^.]\\.)${name}(?![\\w$])`, "g"))].filter((m) => {
    key.lastIndex = m.index;
    return !key.test(code);
  }).map((m) => m.index);
}

const usesBare = (code, identifier) => bareUses(code, identifier).length > 0;

// A bare use followed by `(` that is not the name of a function being declared there (`function name(`).
function callsBare(code, identifier) {
  return bareUses(code, identifier).some((at) => /^\s*\(/.test(code.slice(at + identifier.length))
    && !/\bfunction\s*\*?\s*$/.test(code.slice(0, at)));
}

// The module declares a function with that name, at any depth: `function name(`, `const name = function`,
// `const name = (…) =>` or `const name = x =>`.
function declaresFunction(code, identifier) {
  const name = escape(identifier);
  return new RegExp(`\\bfunction\\s*\\*?\\s*${name}\\s*\\(|\\b(?:const|let|var)\\s+${name}\\s*=\\s*(?:async\\s+)?`
    + "(?:function\\b|\\([^()]*\\)\\s*=>|[\\w$]+\\s*=>)").test(code);
}

// The exported names that `code` uses bare without declaring or importing them; `called`: it also calls the name bare
// without declaring such a function.
function undeclaredNames(code, exported) {
  const declared = declaredNames(code);
  return [...exported].filter((n) => !declared.has(n) && usesBare(code, n))
    .map((n) => ({ name: n, called: callsBare(code, n) && !declaresFunction(code, n) }));
}

// The names of `found` that neither `allowed` (any use) nor `locals` (uses that are not calls) excuse.
function unexcused(found, allowed = [], locals = []) {
  return found.filter(({ name: n, called }) => !allowed.includes(n) && !(locals.includes(n) && !called))
    .map((f) => f.name);
}

const modules = ownModules().map((path) => {
  const source = stripNoise(readFileSync(path, "utf8"));
  return { file: name(path), code: withoutReexports(source), exported: exportedNames(source) };
});
const exportedAll = new Set(modules.flatMap((m) => [...m.exported]));

// For each module, the exported names it uses bare without declaring or importing them.
const undeclared = modules.map(({ file, code }) => ({ file, found: undeclaredNames(code, exportedAll) }));
const entries = (map) => Object.entries(map).flatMap(([file, names]) => names.map((n) => `${file}: ${n}`));

test("every exported name a module uses is imported or declared there", () => {
  const bad = undeclared.flatMap(({ file, found }) => unexcused(found, ALLOWED[file], LOCALS[file])
    .map((n) => `${file}: ${n}`));
  assert.deepEqual(bad.sort(), []);
});

test("every ALLOWED and LOCALS entry is still needed", () => {
  const seen = new Set(undeclared.flatMap(({ file, found }) => found.map((f) => `${file}: ${f.name}`)));
  assert.deepEqual([...entries(ALLOWED), ...entries(LOCALS)].filter((entry) => !seen.has(entry)).sort(), []);
});

test("the scan sees the modules and their exports", () => {
  assert.ok(modules.length >= 15);
  for (const known of ["$", "el", "companionIdle", "correctionEditor"]) assert.ok(exportedAll.has(known), known);
});

test("stripNoise keeps code inside template expressions and drops text, comments and regexes", () => {
  const code = stripNoise("a(`x ${b(`y ${c}`)} z`); // d\n/* e */ f.split(/[,\"]/); g / h; 'i' + \"j\"; k(...l); m.n; o?.p");
  for (const kept of ["a", "b", "c", "f", "g", "h", "k", "l", "m", "o"]) assert.ok(usesBare(code, kept), kept);
  for (const dropped of ["x", "y", "z", "d", "e", "i", "j", "n", "p"]) assert.ok(!usesBare(code, dropped), dropped);
});

test("declaredNames reads top-level declarations and imports", () => {
  const code = stripNoise([
    'import { a, b as c } from "./m.js";',
    'import * as n from "./n.js";',
    'import d from "./d.js";',
    "function f() { const local = 1; }",
    "export async function g() {}",
    "const { h, i: j } = k;",
    "let l;",
  ].join("\n"));
  assert.deepEqual([...declaredNames(code)].sort(), ["a", "c", "d", "f", "g", "h", "j", "l", "n"]);
});

test("a re-export declares nothing: a re-exported name used bare still needs its import", () => {
  const exported = new Set(["x", "y"]);
  const scan = (source) => undeclaredNames(withoutReexports(stripNoise(source)), exported).map((f) => f.name);
  assert.deepEqual(scan('export { x, y as z } from "./x.js";\nexport const w = 1;'), []);
  assert.deepEqual(scan('export { x } from "./x.js";\nexport function f() { return x(1); }'), ["x"]);
  assert.deepEqual(scan('import { x } from "./x.js";\nexport { x } from "./x.js";\nexport const v = x(1);'), []);
});

test("a local named like a component is excused, but a call to the unimported component is not", () => {
  const exported = new Set(["button"]);
  const check = (source) => unexcused(undeclaredNames(stripNoise(source), exported), [], ["button"]);
  const local = [
    "function row(items) {",
    '  const button = el("button");',
    "  button.disabled = true;",
    "  for (const button of items) button.hidden = false;",
    "  return [button, (button) => button.id];",
    "}",
  ].join("\n");
  assert.deepEqual(check(local), []);
  assert.deepEqual(check(`${local}\nfunction more() { return button({ label: "Go" }); }`), ["button"]);
  assert.deepEqual(check(`import { button } from "./b.js";\n${local}\nconst b = button({ label: "Go" });`), []);
  assert.deepEqual(check(`${local}\nfunction other() { function button(x) { return x; } return button(1); }`), []);
  assert.deepEqual(check(`${local}\nconst f = () => { const button = (x) => x; return button(1); };`), []);
  // ALLOWED, unlike LOCALS, excuses calls too.
  assert.deepEqual(unexcused(undeclaredNames(stripNoise("button(1);"), exported), ["button"]), []);
});

test("usesBare skips object keys but not shorthands, ternaries or member-free uses", () => {
  const code = stripNoise('a({ icon: "mic", size }); b(x, { y: 1, z: 2 }); c ? d : e; f({\n  g: 1 }); h.k; m?.n; ...o');
  for (const used of ["a", "size", "x", "c", "d", "e", "o"]) assert.ok(usesBare(code, used), used);
  for (const skipped of ["icon", "y", "z", "g", "k", "n"]) assert.ok(!usesBare(code, skipped), skipped);
});
