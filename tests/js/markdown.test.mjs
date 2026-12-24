// The markdown renderer: parsing, and the nodes it builds in the fake browser (text only, never HTML).
import { test } from "node:test";
import assert from "node:assert/strict";
import { WEB } from "./own-modules.mjs";
import { installFakeBrowser } from "./support/fake-browser.mjs";
import { parseMarkdown, renderMarkdown } from "../../web/markdown.js";

installFakeBrowser({ webDir: WEB, languages: ["en"], routes: {} });

test("code blocks keep their text exactly, also HTML", () => {
  const [block] = parseMarkdown("```ts\n<script>alert(1)</script>\n```");
  assert.deepEqual(block, { type: "code", lang: "ts", text: "<script>alert(1)</script>" });
});
test("an unclosed fence runs to the end", () => {
  assert.equal(parseMarkdown("Intro\n```\nconst a = 1;").at(-1).text, "const a = 1;");
});
test("only https links are links", () => {
  const inl = (s) => parseMarkdown(s)[0].inlines;
  assert.deepEqual(inl("[x](https://docs.nestjs.com/guards)")[0], { type: "link", text: "x", href: "https://docs.nestjs.com/guards" });
  for (const bad of ["[x](javascript:alert(1))", "[x](http://a.b)", "[x](data:text/html,1)"])
    assert.equal(inl(bad).some((i) => i.type === "link"), false);
});
test("headings, lists, emphasis and inline code", () => {
  const blocks = parseMarkdown("# A\n## B\n### C\n#### D\n\n- one\n* two\n\n1. first\n2. second\n\nSome **b**, *i* and `c`.");
  assert.deepEqual(blocks.slice(0, 4).map((b) => b.level), [1, 2, 3, 3]);
  assert.deepEqual(blocks[4], { type: "list", ordered: false, items: [[{ type: "text", text: "one" }], [{ type: "text", text: "two" }]] });
  assert.equal(blocks[5].ordered, true);
  assert.equal(blocks[5].items.length, 2);
  assert.deepEqual(blocks[6].inlines.filter((i) => i.type !== "text"),
    [{ type: "strong", text: "b" }, { type: "em", text: "i" }, { type: "code", text: "c" }]);
});
test("a heading keeps a # that is part of its text; only a closing run after a space goes", () => {
  const text = (line) => parseMarkdown(line)[0].inlines.map((i) => i.text).join("");
  assert.equal(text("# Learn C#"), "Learn C#");
  assert.equal(text("## F# and C##"), "F# and C##");
  assert.equal(text("## Title ##"), "Title");
  assert.equal(text("### C# #  "), "C#");
  assert.equal(text("# Title"), "Title");
});
test("empty text is no blocks", () => assert.deepEqual(parseMarkdown(""), []));
test("renderMarkdown builds nodes with text only", () => {
  const nodes = renderMarkdown("Hi <b>x</b> [ok](https://a.dev/p)\n\n```\n<img onerror=1>\n```");
  assert.equal(nodes[0].tagName, "P");
  assert.equal(nodes[0].textContent, "Hi <b>x</b> ok");
  const link = [...nodes[0].childNodes].find((n) => n.tagName === "A");
  assert.equal(link.href, "https://a.dev/p");
  assert.equal(link.target, "_blank");
  assert.equal(link.rel, "noopener noreferrer");
  assert.equal(nodes[1].tagName, "PRE");
  assert.equal(nodes[1].childNodes[0].tagName, "CODE");
  assert.equal(nodes[1].textContent, "<img onerror=1>");
});
test("a long code line scrolls inside its block without shrinking vertically", () => {
  const [pre] = renderMarkdown("```\n" + "x".repeat(500) + "\n```");
  const classes = pre.className.split(" ");
  assert.ok(classes.includes("overflow-x-auto"));
  assert.ok(classes.includes("shrink-0"));
});
