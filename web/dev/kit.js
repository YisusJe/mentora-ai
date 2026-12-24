// The component gallery (web/dev/kit.html, served at /static/dev/kit.html): a developer page, not part of the
// interface. It shows every base component in each variant, to check them in the light and dark themes (they follow
// the system) and from 360 px wide. Its sample texts are plain English on purpose, not translation keys; the bars show
// the app's real texts, in English or, with ?lang=es, in Spanish.
import { createTranslator, setTranslator } from "../i18n.js";
import { ICONS } from "../components/icons.js";
import { button, iconButton } from "../components/button.js";
import { field, select, textArea, textInput } from "../components/field.js";
import { card } from "../components/card.js";
import { tag } from "../components/tag.js";
import { affectionBar, levelBar } from "../components/level-bar.js";
import { createSheet } from "../components/sheet.js";
import { createCollapsible } from "../components/collapsible.js";

const VARIANTS = ["primary", "tonal", "ghost", "danger"];
const SIZES = ["md", "sm"];
const TONES = ["neutral", "accent", "ok", "bad"];
const LEVELS = [1, 5, 10, 15, 20];
// One sample per tone of the affection bar (mood tones in app/coach/bond.py), as /api/companion would send it.
const AFFECTION_MAX = 200;
const TIERS = [["cool", 10], ["slate", 30], ["amber", 50], ["coral", 70], ["rose", 90], ["magenta", 120],
  ["crimson", 180]];
const LONG = "A very long label that has to wrap onto a second line instead of pushing the page sideways at 360 px";
const LONG_WORD = "Pneumonoultramicroscopicsilicovolcanoconiosis_and_an_identifier_without_any_spaces";
// A long paragraph for the sheet, repeated so that its body has to scroll at every width.
const PARAGRAPH = "When you answer a question about a project, start with the situation in one or two sentences, then "
  + "say what your part was, what you did step by step and what came out of it. Keep the verbs in the past, name "
  + "the numbers you are sure of and leave out the ones you are not. If you get lost, it is fine to pause, take a "
  + "breath and say where you were going; the person listening cares more about a clear thread than about speed.";

async function readLocale(code) {
  const response = await fetch(new URL(`../locales/${code}.json`, import.meta.url));
  if (!response.ok) throw new Error(`${code}.json answered ${response.status}`);
  return response.json();
}

// The app's translator: English, or Spanish with ?lang=es (with English for the keys it lacks). If a file cannot be
// read, the bars show their keys.
async function installTranslator() {
  const lang = new URLSearchParams(location.search).get("lang") === "es" ? "es" : "en";
  try {
    const english = await readLocale("en");
    setTranslator(createTranslator(lang, lang === "en" ? english : await readLocale(lang), english));
    document.documentElement.lang = lang;
  } catch (err) {
    console.warn("The locale files could not be read; the bars show their keys.", err);
  }
}

function make(tagName, className, text) {
  const node = document.createElement(tagName);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function row(...nodes) {
  const node = make("div", "flex flex-wrap items-center gap-2");
  node.append(...nodes);
  return node;
}

const note = (text) => make("p", "m-0 text-sm text-muted", text);
const capitalized = (word) => word.charAt(0).toUpperCase() + word.slice(1);

// A titled section: its heading on the page background and its samples on a card (unless `onCard` is false).
function section(title, nodes, { onCard = true } = {}) {
  const node = make("section", "flex min-w-0 flex-col gap-2");
  const body = onCard ? card() : make("div", "flex min-w-0 flex-col gap-3");
  body.append(...nodes);
  node.append(make("h2", "m-0 text-lg font-semibold", title), body);
  return node;
}

function buttons() {
  return SIZES.flatMap((size) => [
    note(`Size ${size}: plain, with an icon, disabled`),
    row(...VARIANTS.map((variant) => button({ label: capitalized(variant), variant, size }))),
    row(
      button({ label: "Talk", variant: "primary", size, icon: "mic" }),
      button({ label: "How it sounds", variant: "tonal", size, icon: "volume-2" }),
      button({ label: "I said it right", variant: "ghost", size, icon: "check" }),
      button({ label: "Remove", variant: "danger", size, icon: "trash-2" }),
    ),
    row(...VARIANTS.map((variant) => {
      const node = button({ label: capitalized(variant), variant, size });
      node.disabled = true;
      return node;
    })),
  ]);
}

function iconButtons() {
  const names = Object.keys(ICONS);
  const rows = VARIANTS.flatMap((variant) => [
    note(capitalized(variant)),
    row(...names.map((name) => iconButton({ icon: name, label: name, variant }))),
  ]);
  const disabled = names.map((name) => {
    const node = iconButton({ icon: name, label: name });
    node.disabled = true;
    return node;
  });
  return [...rows, note("Disabled"), row(...disabled)];
}

function fields() {
  const voice = select({ id: "kit-voice" });
  for (const label of ["Heart (af_heart)", "Bella (af_bella)", "Emma (bf_emma)"]) voice.append(make("option", "", label));
  const locked = textInput({ id: "kit-locked", placeholder: "Not now" });
  locked.disabled = true;
  return [
    field({ label: "Topic", control: textInput({ id: "kit-topic", placeholder: "e.g. my last project", maxLength: 200 }),
      hint: "Optional: what you want to talk about." }),
    field({ label: "Your story", control: textArea({ id: "kit-story", rows: 4, placeholder: "Tell it in your words" }),
      hint: "Up to 20000 characters." }),
    field({ label: "Voice", control: voice, hint: "A select with three options." }),
    field({ label: "Name", control: textInput({ id: "kit-name" }) }),
    field({ label: "Disabled", control: locked, hint: "This field is disabled." }),
  ];
}

// A card as a screen would fill it: a word of the pronunciation history.
function sampleCard() {
  const head = make("div", "flex flex-wrap items-center justify-between gap-2");
  head.append(make("span", "text-lg font-bold", "schedule"), tag("level 9 of 20", "accent"));
  return [
    head,
    levelBar(9).node,
    note("expected /ˈskɛdʒuːl/, sounded /ɛsˈkɛdul/"),
    row(
      button({ label: "Practice", variant: "primary", size: "sm", icon: "mic" }),
      button({ label: "How it sounds", variant: "tonal", size: "sm", icon: "play" }),
      button({ label: "I said it right", variant: "ghost", size: "sm" }),
      button({ label: "Remove", variant: "danger", size: "sm" }),
    ),
  ];
}

function affectionBars() {
  return TIERS.flatMap(([tone, affection]) => {
    const bar = affectionBar();
    bar.set({ affection, affection_max: AFFECTION_MAX, mood: { id: tone, tone, label: tone, face: "neutral" } });
    return [note(`Tone ${tone}`), bar.node];
  });
}

function longLabels() {
  return [
    row(button({ label: LONG, variant: "tonal" }), button({ label: LONG_WORD, variant: "ghost" })),
    row(button({ label: LONG, variant: "primary", size: "sm", icon: "sparkles" }),
      button({ label: LONG_WORD, variant: "danger", size: "sm", icon: "x" })),
    row(tag(LONG, "accent"), tag(LONG_WORD, "neutral")),
    field({ label: LONG_WORD, control: textInput({ id: "kit-long", placeholder: LONG }), hint: LONG }),
  ];
}

// The bottom sheet: a button that opens it and a line that counts its onClose calls. Its `node` goes into the page
// (hidden while closed). Inside: a field, a button, a long text that scrolls and a button that closes it from code.
function sheetSection() {
  let closes = 0;
  const status = note("onClose calls: 0");
  status.id = "kit-sheet-status";
  const sheet = createSheet({ label: "Sample sheet", onClose: () => {
    closes += 1;
    status.textContent = `onClose calls: ${closes}`;
  } });
  sheet.body.append(
    make("p", "m-0 italic text-muted", "“I have worked there since two years…”"),
    field({ label: "What you actually said", control: textInput({ id: "kit-sheet-text",
      placeholder: "I have worked there for two years" }) }),
    row(button({ label: "Your voice", variant: "tonal", size: "sm", icon: "play" })),
    ...[1, 2, 3].map(() => make("p", "m-0 leading-relaxed", PARAGRAPH)),
    row(button({ label: "Done (closes it from code)", variant: "primary", onClick: () => sheet.close() })),
  );
  const opener = button({ label: "Open the sheet", variant: "primary", id: "kit-open-sheet",
    onClick: () => sheet.open(opener) });
  return [
    note("Tab cycles inside it; Escape, a tap on the dimmed page, the close button or dragging its top bar down "
      + "more than 80 px closes it, and the focus comes back to this button. It slides up unless the system asks "
      + "for reduced motion."),
    row(opener),
    status,
    sheet.node,
  ];
}

// Two collapsible panels on the page background, one open and one closed with a long title, and a line that shows
// their last onToggle call.
function collapsibles() {
  const status = note("onToggle: not called yet");
  status.id = "kit-collapsible-status";
  const report = (which) => (open) => { status.textContent = `onToggle: ${which} ${open ? "opened" : "closed"}`; };
  const help = createCollapsible({ title: "Story help", onToggle: report("first") });
  help.body.append(
    note("Key points: the bug, how you found it, the fix, what changed after."),
    row(button({ label: "See the points", variant: "tonal", size: "sm" })),
  );
  const closed = createCollapsible({ title: LONG, open: false, onToggle: report("second") });
  closed.body.append(make("p", "m-0 leading-relaxed", PARAGRAPH));
  return [help.node, closed.node, status];
}

// Builds the gallery into `root` (the page's #kit), after installing the translator the bars use.
export async function buildKit(root) {
  await installTranslator();
  root.className = "mx-auto flex max-w-5xl min-w-0 flex-col gap-6 p-4";
  root.replaceChildren(
    make("h1", "m-0 text-2xl font-bold", "Component kit"),
    note("Every base component and variant. The theme follows the system (light or dark); add ?lang=es to see the "
      + "bars in Spanish. Tab through the page to check the focus indicator."),
    section("Buttons", buttons()),
    section("Icon buttons", iconButtons()),
    section("Fields", fields()),
    section("Card", sampleCard()),
    section("Tags", [row(...TONES.map((tone) => tag(`${capitalized(tone)} tag`, tone)))]),
    section("Level bar", LEVELS.map((level) => levelBar(level).node)),
    section("Affection bar", affectionBars()),
    section("Very long labels", longLabels()),
    section("Bottom sheet", sheetSection()),
    section("Collapsible panels", collapsibles(), { onCard: false }),
    section("On the page background", [
      row(...VARIANTS.map((variant) => button({ label: capitalized(variant), variant }))),
      row(...VARIANTS.map((variant) => iconButton({ icon: "plus", label: `Add (${variant})`, variant }))),
      row(...TONES.map((tone) => tag(`${capitalized(tone)} tag`, tone))),
    ], { onCard: false }),
  );
}
