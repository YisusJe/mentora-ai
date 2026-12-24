// A small fake of the DOM and of the browser globals that the page's start-up reaches. Not a browser and not a test
// file: installFakeBrowser() puts `document`, `navigator`, `location`, `fetch`, `ResizeObserver`, a small `window`
// (with matchMedia for width queries) and the element classes the page tests with instanceof on globalThis, with the
// body of web/index.html, and fetch answers from a table of routes.
import { readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { fileURLToPath } from "node:url";

// --- Events: listeners run in order on the target and, if the event bubbles, on each ancestor up to the document ---

export class FakeEvent {
  constructor(type, { bubbles = false } = {}) {
    this.type = type;
    this.bubbles = bubbles;
    this.target = null;
    this.currentTarget = null;
    this.defaultPrevented = false;
    this.stopped = false;
  }

  preventDefault() { this.defaultPrevented = true; }
  stopPropagation() { this.stopped = true; }
}

class FakeEventTarget {
  #listeners = new Map();

  addEventListener(type, handler) {
    if (!this.#listeners.has(type)) this.#listeners.set(type, []);
    this.#listeners.get(type).push(handler);
  }

  removeEventListener(type, handler) {
    this.#listeners.set(type, (this.#listeners.get(type) ?? []).filter((h) => h !== handler));
  }

  dispatchEvent(event) {
    event.target ??= this;
    for (let node = this; node && !event.stopped; node = event.bubbles ? node.parentNode : null) {
      event.currentTarget = node;
      for (const handler of [...(node.#listeners.get(event.type) ?? [])]) {
        // Like a browser, an exception in a listener is reported (here: as an uncaught exception) and the rest run.
        try { handler.call(node, event); } catch (err) { queueMicrotask(() => { throw err; }); }
      }
    }
    return !event.defaultPrevented;
  }
}

// --- Nodes ---

// Where scrollIntoView() calls are recorded: the record of the last installFakeBrowser().
let scrollRecord = [];

// What children and options return (an HTMLCollection): indexed, with length and item(), iterable, without forEach or
// array methods (the page cannot rely on them in a browser either).
function collection(items) {
  const list = { length: items.length, item: (i) => items[i] ?? null,
    [Symbol.iterator]: () => items[Symbol.iterator]() };
  items.forEach((node, i) => { list[i] = node; });
  return list;
}

// What querySelectorAll returns (a NodeList): a collection with forEach.
const nodeList = (items) => Object.assign(collection(items), { forEach: (fn) => items.forEach(fn) });

function* descendants(node) {
  for (const child of node.childNodes) {
    if (child.nodeType !== 1) continue;
    yield child;
    yield* descendants(child);
  }
}

// Selectors: compound selectors (tag, #id, .class, e.g. "button.tab.active"), comma-separated. Anything else
// (combinators, attributes, pseudo-classes) throws instead of matching wrongly.
const COMPOUND = /^([a-zA-Z][\w-]*)?((?:[#.][\w-]+)*)$/;

function matches(node, selector) {
  return selector.split(",").some((one) => {
    const parts = COMPOUND.exec(one.trim());
    if (!parts || !one.trim()) throw new Error(`fake-browser: unsupported selector "${selector}"`);
    if (parts[1] && node.tagName !== parts[1].toUpperCase()) return false;
    return [...parts[2].matchAll(/([#.])([\w-]+)/g)]
      .every(([, mark, name]) => (mark === "#" ? node.id === name : node.classList.contains(name)));
  });
}

// The top of a node's tree: the document if the node is in it.
function rootOf(node) {
  while (node.parentNode) node = node.parentNode;
  return node;
}

// Whether an element is rendered, as far as a fake without stylesheets can tell: neither it nor an ancestor has the
// hidden attribute or the `hidden` class.
function rendered(node) {
  for (let current = node; current?.nodeType === 1; current = current.parentNode) {
    if (current.hidden || current.classList.contains("hidden")) return false;
  }
  return true;
}

class FakeNode extends FakeEventTarget {
  parentNode = null;

  get isConnected() { return rootOf(this) instanceof FakeDocument; }
  remove() { this.parentNode?.removeChild(this); }
}

class FakeText extends FakeNode {
  nodeType = 3;

  constructor(data) {
    super();
    this.data = String(data);
  }

  get textContent() { return this.data; }
  set textContent(value) { this.data = String(value ?? ""); }
}

class ClassList {
  #element;

  constructor(element) { this.#element = element; }

  #names() { return this.#element.className.split(/\s+/).filter(Boolean); }
  #write(names) { this.#element.className = [...new Set(names)].join(" "); }
  contains(name) { return this.#names().includes(name); }
  add(...names) { this.#write([...this.#names(), ...names]); }
  remove(...names) { this.#write(this.#names().filter((name) => !names.includes(name))); }

  toggle(name, force) {
    const on = force === undefined ? !this.contains(name) : Boolean(force);
    if (on) this.add(name);
    else this.remove(name);
    return on;
  }
}

// An element's inline style: its properties as plain fields (`style.width = "35%"`), and custom properties (`--name`)
// through setProperty, read back with getPropertyValue.
class FakeStyle {
  setProperty(name, value) { this[name] = String(value); }
  removeProperty(name) {
    const old = this[name] ?? "";
    delete this[name];
    return old;
  }

  getPropertyValue(name) { return this[name] ?? ""; }
}

// Without layout every box is empty: no rectangles, and a bounding box of zeros.
const NO_RECT = Object.freeze({ x: 0, y: 0, top: 0, left: 0, right: 0, bottom: 0, width: 0, height: 0 });

class FakeElement extends FakeNode {
  nodeType = 1;
  childNodes = [];
  id = "";
  className = "";
  dataset = {};
  style = new FakeStyle();
  hidden = false;
  disabled = false;
  checked = false;
  classList = new ClassList(this);
  #attributes = new Map();
  #value; // an <option> without a value set gives its text

  constructor(tagName) {
    super();
    this.tagName = tagName.toUpperCase();
    if (this.tagName === "OPTION") this.selected = false;
    if (this.tagName === "DETAILS") this.open = false;
  }

  get children() { return collection(this.childNodes.filter((node) => node.nodeType === 1)); }
  getClientRects() { return []; }
  getBoundingClientRect() { return NO_RECT; }
  get textContent() { return this.childNodes.map((node) => node.textContent).join(""); }
  set textContent(value) { this.replaceChildren(...(value === null || value === "" ? [] : [String(value)])); }

  // A <select>'s value is its selected option's ("" if none). Setting it selects the first option with that value, or
  // none: a value set before its option exists is lost, as in a browser.
  get value() {
    if (this.tagName === "SELECT") return [...this.options].find((option) => option.selected)?.value ?? "";
    if (this.tagName === "OPTION" && this.#value === undefined) return this.textContent;
    return this.#value ?? "";
  }

  set value(value) {
    if (this.tagName !== "SELECT") {
      this.#value = String(value);
      return;
    }
    let found = false;
    for (const option of this.options) {
      option.selected = !found && option.value === String(value);
      found ||= option.selected;
    }
  }

  get options() {
    if (this.tagName !== "SELECT") return undefined;
    return collection([...descendants(this)].filter((node) => node.tagName === "OPTION"));
  }

  // The browser's selectedness setting, run when a <select>'s options change: without a selected option, the first one.
  #childrenChanged() {
    const first = this.tagName === "SELECT" ? this.options[0] : undefined;
    if (first && ![...this.options].some((option) => option.selected)) first.selected = true;
  }

  setAttribute(name, value) { this.#attributes.set(name, String(value)); }
  getAttribute(name) { return this.#attributes.get(name) ?? null; }
  removeAttribute(name) { this.#attributes.delete(name); }

  toggleAttribute(name, force) {
    const on = force === undefined ? !this.#attributes.has(name) : Boolean(force);
    if (on) this.#attributes.set(name, "");
    else this.#attributes.delete(name);
    return on;
  }

  #adopt(nodes) {
    return nodes.map((node) => {
      const child = typeof node === "string" ? new FakeText(node) : node;
      child.remove();
      child.parentNode = this;
      return child;
    });
  }

  append(...nodes) {
    this.childNodes.push(...this.#adopt(nodes));
    this.#childrenChanged();
  }

  appendChild(node) { this.append(node); return node; }

  prepend(...nodes) {
    this.childNodes.unshift(...this.#adopt(nodes));
    this.#childrenChanged();
  }

  after(...nodes) {
    const parent = this.parentNode;
    const adopted = parent.#adopt(nodes);
    parent.childNodes.splice(parent.childNodes.indexOf(this) + 1, 0, ...adopted);
    parent.#childrenChanged();
  }

  before(...nodes) {
    const parent = this.parentNode;
    const adopted = parent.#adopt(nodes);
    parent.childNodes.splice(parent.childNodes.indexOf(this), 0, ...adopted);
    parent.#childrenChanged();
  }

  // This element leaves its parent and `nodes` take its place, in order. Replacing an element with itself among the
  // new nodes is not supported (it throws instead of doing it wrongly).
  replaceWith(...nodes) {
    if (nodes.includes(this)) throw new Error("fake-browser: replaceWith() with the element itself is not supported");
    const parent = this.parentNode;
    if (!parent) return;
    const adopted = parent.#adopt(nodes); // each new node first leaves where it was (perhaps beside this one)
    parent.childNodes.splice(parent.childNodes.indexOf(this), 1, ...adopted);
    this.parentNode = null;
    parent.#childrenChanged();
  }

  replaceChildren(...nodes) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.append(...nodes);
  }

  removeChild(node) {
    this.childNodes = this.childNodes.filter((child) => child !== node);
    node.parentNode = null;
    this.#childrenChanged();
    return node;
  }

  querySelectorAll(selector) { return nodeList([...descendants(this)].filter((node) => matches(node, selector))); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] ?? null; }

  // The element itself or its nearest ancestor that matches, or null.
  closest(selector) {
    for (let node = this; node?.nodeType === 1; node = node.parentNode) if (matches(node, selector)) return node;
    return null;
  }

  // Whether `node` is this element or inside it.
  contains(node) {
    for (let current = node; current; current = current.parentNode) if (current === this) return true;
    return false;
  }

  click() {
    if (this.disabled) return;
    const allowed = this.dispatchEvent(new FakeEvent("click", { bubbles: true }));
    if (allowed && this.tagName === "SUMMARY" && this.parentNode?.tagName === "DETAILS") {
      this.parentNode.open = !this.parentNode.open;
      this.parentNode.dispatchEvent(new FakeEvent("toggle"));
    }
  }

  // Like a browser, only an element in the document, and rendered, takes the focus; the document keeps it as its
  // activeElement.
  focus() {
    const root = rootOf(this);
    if (root instanceof FakeDocument && rendered(this)) root.focused = this;
  }

  // Without layout there is nothing to scroll: the call is only recorded (record.scrolls).
  scrollIntoView(options) {
    scrollRecord.push({ target: this, options });
  }
}

// The element classes the page tests with instanceof (HTMLInputElement…): as in a browser, an element is an instance of
// the class of its tag.
function elementClass(tagName) {
  return class {
    static [Symbol.hasInstance](node) { return node instanceof FakeElement && node.tagName === tagName; }
  };
}

// Without layout no size ever changes: observing is accepted and the callback never runs.
class FakeResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

// --- Media queries: one condition on the window's width, "(max-width: Npx)", "(min-width: Npx)" or the range syntax
// "(width < Npx)" (also <=, > and >=) ---

const WIDTH_QUERY = /^\(\s*(?:(max|min)-width:\s*|width\s*(<=|>=|<|>)\s*)(\d+(?:\.\d+)?)px\s*\)$/;

const COMPARE = {
  max: (width, limit) => width <= limit,
  min: (width, limit) => width >= limit,
  "<": (width, limit) => width < limit,
  "<=": (width, limit) => width <= limit,
  ">": (width, limit) => width > limit,
  ">=": (width, limit) => width >= limit,
};

// What matchMedia returns: `matches` follows the window's width, and a `change` event (with `matches` and `media`)
// fires on each list whose answer a resize changes.
class FakeMediaQueryList extends FakeEventTarget {
  #test;

  constructor(media, viewport) {
    super();
    const parts = WIDTH_QUERY.exec(media);
    if (!parts) throw new Error(`fake-browser: unsupported media query "${media}"`);
    const compare = COMPARE[parts[1] ?? parts[2]];
    const limit = Number(parts[3]);
    this.media = media;
    this.onchange = null;
    this.#test = () => compare(viewport.width, limit);
  }

  get matches() { return this.#test(); }
}

// --- The document: <html lang> and the body of web/index.html ---

const VOID_TAGS = new Set(["br", "hr", "img", "input", "link", "meta", "source"]);

// The window's width unless a test gives another (1024: a medium screen); the page fills it (no scrollbar) unless a
// test changes documentElement.clientWidth.
const VIEWPORT_WIDTH = 1024;

// Appends the elements and texts of `html` (tags with plain attributes, as in web/index.html) to `parent`.
function parseInto(parent, html) {
  const stack = [parent];
  const tokens = /<(\/?)([a-zA-Z][\w-]*)((?:\s+[\w-]+(?:="[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
  for (const [, closing, tag, attributes, selfClosing, text] of html.matchAll(tokens)) {
    if (text !== undefined) {
      if (text.trim()) stack.at(-1).append(text.trim());
    } else if (closing) {
      stack.pop();
    } else {
      const node = new FakeElement(tag);
      for (const [, name, value = ""] of attributes.matchAll(/([\w-]+)(?:="([^"]*)")?/g)) {
        if (name === "id") node.id = value;
        else if (name === "class") node.className = value;
        else node.setAttribute(name, value);
      }
      stack.at(-1).append(node);
      if (!selfClosing && !VOID_TAGS.has(tag.toLowerCase())) stack.push(node);
    }
  }
}

class FakeDocument extends FakeEventTarget {
  focused = null;

  constructor(html, width) {
    super();
    const body = /<body[^>]*>([\s\S]*)<\/body>/i.exec(html);
    if (!body) throw new Error("fake-browser: index.html has no <body>");
    this.documentElement = new FakeElement("html");
    this.documentElement.parentNode = this;
    this.documentElement.lang = /<html[^>]*\slang="([^"]*)"/i.exec(html)?.[1] ?? "";
    this.documentElement.clientWidth = width;
    this.body = new FakeElement("body");
    this.documentElement.append(this.body);
    parseInto(this.body, body[1]);
  }

  // The focused element, or the body when none is (or it left the document, or is no longer rendered).
  get activeElement() { return this.focused?.isConnected && rendered(this.focused) ? this.focused : this.body; }

  createElement(tag) { return new FakeElement(tag); }

  // An element of another namespace (SVG): like a browser, its tagName keeps the case it was given.
  createElementNS(namespaceURI, tag) {
    const node = new FakeElement(tag);
    node.tagName = tag;
    node.namespaceURI = namespaceURI;
    return node;
  }

  createTextNode(data) { return new FakeText(data); }
  getElementById(id) { return [...descendants(this.documentElement)].find((node) => node.id === id) ?? null; }
  querySelectorAll(selector) { return this.documentElement.querySelectorAll(selector); }
  querySelector(selector) { return this.documentElement.querySelector(selector); }
}

// --- fetch ---

// The path the page asks its server for. The files next to the modules (file: URLs under web/, e.g. the locale files
// that boot.js resolves against its own URL) are served at /static/… as by the real server.
function pagePath(url, webDir) {
  if (!url.startsWith("file:")) return url;
  const path = relative(webDir, fileURLToPath(url)).replaceAll("\\", "/");
  return path.startsWith("..") ? url : `/static/${path}`;
}

// answer: { status, body } (sent as JSON) or { status, text } (sent as it is).
function response({ status = 200, body, text = JSON.stringify(body) }) {
  return { status, ok: status >= 200 && status < 300, json: async () => JSON.parse(text), text: async () => text };
}

// routes: { "GET /api/profile": answer | (request) => answer }; a function may also return a promise of its answer,
// to answer later. An unrouted request answers 404 and is recorded.
function fakeFetch(webDir, routes, record) {
  return async (input, init = {}) => {
    const request = { method: (init.method ?? "GET").toUpperCase(), path: pagePath(String(input), webDir),
      body: init.body ?? null, cache: init.cache ?? null };
    record.requests.push(request);
    const route = routes[`${request.method} ${request.path}`];
    const answer = await (typeof route === "function" ? route(request) : route);
    if (answer) return response(answer);
    record.unrouted.push(`${request.method} ${request.path}`);
    return response({ status: 404, body: { detail: "Not Found" } });
  };
}

// Installs the fake globals, with a window `width` px wide. Returns the document, the record of what the page did (its
// requests (method, path, body), the unrouted ones, how many times it called location.reload() and its
// scrollIntoView() calls: `scrolls`, { target, options }) and resize(width), which changes the window's width as a
// user dragging its edge would: the media queries whose answer changes fire their `change`.
export function installFakeBrowser({ webDir, languages, routes, width = VIEWPORT_WIDTH }) {
  const record = { requests: [], unrouted: [], reloads: 0, scrolls: [] };
  scrollRecord = record.scrolls;
  const document = new FakeDocument(readFileSync(join(webDir, "index.html"), "utf8"), width);
  const viewport = { width };
  const queries = [];
  const window = {
    innerWidth: width,
    // Without stylesheets, an element's computed style is its inline style.
    getComputedStyle: (node) => node.style,
    matchMedia: (media) => {
      const list = new FakeMediaQueryList(media, viewport);
      queries.push(list);
      return list;
    },
  };
  const resize = (newWidth) => {
    const before = queries.map((list) => list.matches);
    viewport.width = newWidth;
    window.innerWidth = newWidth;
    document.documentElement.clientWidth = newWidth;
    queries.forEach((list, i) => {
      if (list.matches === before[i]) return;
      const event = Object.assign(new FakeEvent("change"), { matches: list.matches, media: list.media });
      list.dispatchEvent(event);
      list.onchange?.(event);
    });
  };
  const globals = {
    document,
    navigator: { languages: Object.freeze([...languages]) },
    location: { protocol: "http:", host: "localhost:8000", reload: () => { record.reloads += 1; } },
    fetch: fakeFetch(webDir, routes, record),
    ResizeObserver: FakeResizeObserver,
    HTMLButtonElement: elementClass("BUTTON"),
    HTMLInputElement: elementClass("INPUT"),
    HTMLSelectElement: elementClass("SELECT"),
    HTMLTextAreaElement: elementClass("TEXTAREA"),
    window,
  };
  for (const [name, value] of Object.entries(globals)) {
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  }
  return { document, record, resize };
}

// Waits until the page has made no request for `quietTurns` turns of the event loop (each turn first runs every
// pending promise reaction, so the answers of the fake fetch have been handled). False if it never gets quiet.
export async function settle(record, quietTurns = 5, maxTurns = 2000) {
  let seen = -1;
  let quiet = 0;
  for (let turn = 0; turn < maxTurns; turn += 1) {
    await new Promise((resolve) => setImmediate(resolve));
    quiet = record.requests.length === seen ? quiet + 1 : 0;
    seen = record.requests.length;
    if (quiet >= quietTurns) return true;
  }
  return false;
}
