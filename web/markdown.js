// A small markdown renderer for text written by Claude. It never builds HTML: every piece of text goes through
// `el` (textContent), and only https links become anchors.
import { el } from "./ui.js";
import { FOCUS_RING } from "./components/classes.js";

export const CODE_BLOCK = "my-2 max-w-full shrink-0 overflow-x-auto rounded-[10px] bg-bg p-3 text-sm text-text";
export const INLINE_CODE = "rounded bg-bg px-1 font-mono text-[0.9em] text-text";
// A link is a control: it shows the focus ring like every other one.
export const LINK = `rounded-sm text-accent underline underline-offset-2 ${FOCUS_RING}`;
export const MD_LIST = "my-2 flex flex-col gap-1 pl-6";

const HEADING_CLASSES = {
  1: "mt-4 mb-2 text-xl font-semibold text-text",
  2: "mt-4 mb-2 text-lg font-semibold text-text",
  3: "mt-3 mb-1 text-base font-semibold text-text",
};
const PARAGRAPH = "my-2 text-text wrap-anywhere";

const FENCE = /^\s*```\s*([\w+#.-]*)\s*$/;
// A closing run of # goes only after a space ("## Title ##"): in "# Learn C#" the # is the heading's text.
const HEADING = /^\s{0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const ITEM = /^\s*([-*+]|\d+[.)])\s+(.*)$/;
const INLINE = /`([^`\n]+)`|\*\*([^*\n]+)\*\*|\*([^*\s][^*\n]*)\*|\[([^\]\n]+)\]\(([^)\s]*)\)/g;

export function parseInlines(text) {
  const inlines = [];
  let last = 0;
  const pushText = (s) => {
    if (!s) return;
    const prev = inlines.at(-1);
    if (prev && prev.type === "text") prev.text += s;
    else inlines.push({ type: "text", text: s });
  };
  for (const m of text.matchAll(INLINE)) {
    pushText(text.slice(last, m.index));
    last = m.index + m[0].length;
    if (m[1] !== undefined) inlines.push({ type: "code", text: m[1] });
    else if (m[2] !== undefined) inlines.push({ type: "strong", text: m[2] });
    else if (m[3] !== undefined) inlines.push({ type: "em", text: m[3] });
    else if (isHttps(m[5])) inlines.push({ type: "link", text: m[4], href: m[5] });
    else pushText(m[0]); // not a safe link: keep it as plain text
  }
  pushText(text.slice(last));
  return inlines;
}

function isHttps(href) {
  try {
    return new URL(href).protocol === "https:";
  } catch {
    return false;
  }
}

export function parseMarkdown(text) {
  const lines = String(text ?? "").replace(/\r\n?/g, "\n").split("\n");
  const blocks = [];
  let paragraph = [];
  let list = null;
  const flush = () => {
    if (paragraph.length) blocks.push({ type: "paragraph", inlines: parseInlines(paragraph.join(" ")) });
    paragraph = [];
    list = null;
  };
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const fence = FENCE.exec(line);
    if (fence) {
      flush();
      const body = [];
      i++;
      while (i < lines.length && !FENCE.test(lines[i])) body.push(lines[i++]);
      blocks.push({ type: "code", lang: fence[1], text: body.join("\n") });
      continue;
    }
    if (!line.trim()) { flush(); continue; }
    const heading = HEADING.exec(line);
    if (heading) {
      flush();
      blocks.push({ type: "heading", level: Math.min(heading[1].length, 3), inlines: parseInlines(heading[2]) });
      continue;
    }
    const item = ITEM.exec(line);
    if (item) {
      const ordered = /\d/.test(item[1]);
      if (paragraph.length) flush();
      if (!list || list.ordered !== ordered) {
        list = { type: "list", ordered, items: [] };
        blocks.push(list);
      }
      list.items.push(parseInlines(item[2]));
      continue;
    }
    list = null;
    paragraph.push(line.trim());
  }
  flush();
  return blocks;
}

function inlineNode(inline) {
  switch (inline.type) {
    case "code": return el("code", INLINE_CODE, inline.text);
    case "strong": return el("strong", "font-semibold", inline.text);
    case "em": return el("em", "italic", inline.text);
    case "link": {
      const a = el("a", LINK, inline.text);
      a.href = inline.href;
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      return a;
    }
    default: return document.createTextNode(inline.text);
  }
}

const withInlines = (node, inlines) => {
  for (const inline of inlines) node.append(inlineNode(inline));
  return node;
};

export function renderMarkdown(text) {
  return parseMarkdown(text).map((block) => {
    if (block.type === "heading") return withInlines(el(`h${block.level + 2}`, HEADING_CLASSES[block.level]), block.inlines);
    if (block.type === "code") {
      const pre = el("pre", CODE_BLOCK);
      pre.append(el("code", "font-mono whitespace-pre", block.text));
      return pre;
    }
    if (block.type === "list") {
      const list = el(block.ordered ? "ol" : "ul", `${MD_LIST} ${block.ordered ? "list-decimal" : "list-disc"}`);
      for (const item of block.items) list.append(withInlines(el("li", "text-text wrap-anywhere"), item));
      return list;
    }
    return withInlines(el("p", PARAGRAPH), block.inlines);
  });
}
