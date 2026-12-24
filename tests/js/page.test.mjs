// Boots the real page (web/app.js) in a fake browser (support/fake-browser.mjs) and checks how it is built: the
// header's menu, the profile button and the screens' panels, how they change the screen, the interface language
// picked at start-up (also when a locale file is missing or broken), how the language selector in Profile saves and
// reloads, how the session's microphone records, sends and cancels, and the class panel with its sections and voice.
// Each scenario runs in a fresh Node process (support/boot-page.mjs), since the page's modules keep state.
import { test } from "node:test";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { WEB } from "./own-modules.mjs";

const PAGE = fileURLToPath(new URL("./support/boot-page.mjs", import.meta.url));
const readLocale = (name) => JSON.parse(readFileSync(join(WEB, "locales", name), "utf8"));
const en = readLocale("en.json");
const es = readLocale("es.json");
const index = readLocale("index.json");

// The menu's items in order, with the key of each label (menuList in web/shell.js); Profile is the profile button's.
const MENU_KEYS = {
  conversation: "shell.tab_conversation",
  interview: "shell.tab_interview",
  lessons: "shell.tab_lessons",
  stories: "shell.tab_stories",
  classes: "shell.tab_classes",
  pronunciation: "shell.tab_pronunciation",
};
const PROFILE_KEY = "shell.tab_profile";
const SCREENS = [...Object.keys(MENU_KEYS), "profile"]; // each has its panel, #tab-<screen>
const BARE_KEY = /^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$/;
const SPANISH = /[áéíóúñ¿¡ÁÉÍÓÚÑ]/;
// The only texts with Spanish letters an English page may show, each where it shows:
const SPANISH_IN_ENGLISH = [
  // the Spanish option of the language selector, named in its own language (index.json);
  { id: "profile-language", kind: "text", text: index.find((locale) => locale.code === "es").name },
  // the profile name placeholder, which still carries a personal example (a later project removes it).
  { id: "profile-name", kind: "placeholder", text: en["profile.name_placeholder"] },
];
const LOCALE = (name) => `GET /static/locales/${name}`; // where the page asks for a locale file (next to boot.js)
const BOOT_TIMEOUT_MS = 15000; // a boot takes well under a second

// Where the session's boxes are (support/boot-page.mjs, places) from medium up, and on narrow screens. From medium up
// the class panel is above the chat (in #practice, outside the column).
const IN_THE_COLUMN = {
  "class-box": { place: "top", in: "practice" },
  "story-box": { place: "aside", in: "feedback-column" },
  "lesson-box": { place: "aside", in: "feedback-column" },
  "report-box": { place: "aside", in: "feedback-column" },
  "feedback-list": { place: "aside", in: "feedback-column" },
  "immersion-note": { place: null, in: "feedback-column" },
};
const NARROW_PLACES = {
  "class-box": { place: "help", in: "help-panel" },
  "story-box": { place: "help", in: "help-panel" },
  "lesson-box": { place: "help", in: "help-panel" },
  "report-box": { place: "summary", in: "summary-view" },
  "feedback-list": { place: "sheet", in: "feedback-sheet" },
  "immersion-note": { place: null, in: "practice" }, // above the chat
};

// Boots the page for one scenario (see support/boot-page.mjs) and returns its summary. A boot that does not finish in
// time is killed, so the suite never hangs.
function bootPage(scenario) {
  return new Promise((resolve, reject) => {
    const child = spawn(process.execPath, [PAGE]);
    let out = "";
    let err = "";
    const timer = setTimeout(() => {
      child.kill();
      reject(new Error(`the page process did not finish in ${BOOT_TIMEOUT_MS / 1000} s:\n${err}`));
    }, BOOT_TIMEOUT_MS);
    child.stdout.setEncoding("utf8").on("data", (chunk) => { out += chunk; });
    child.stderr.setEncoding("utf8").on("data", (chunk) => { err += chunk; });
    child.on("error", reject);
    child.on("close", (code) => {
      clearTimeout(timer);
      try {
        if (code !== 0) throw new Error(`exit code ${code}`);
        resolve(JSON.parse(out));
      } catch (cause) {
        reject(new Error(`the page process failed (${cause.message}):\n${err}${out}`));
      }
    });
    child.stdin.end(JSON.stringify({ routes: {}, ...scenario }));
  });
}

// Every control of the page (support/boot-page.mjs, controls) has an accessible name and the focus ring, and a link
// that opens a new tab does not give it the page (rel noopener).
function assertControls(page) {
  assert.ok(page.controls.length > 0, "the page has controls");
  assert.deepEqual(page.controls.filter((control) => !control.name), [], "controls without an accessible name");
  assert.deepEqual(page.controls.filter((control) => !control.ring), [], "controls without the focus ring");
  assert.deepEqual(page.controls.filter((control) => control.target === "_blank"
    && !String(control.rel).split(" ").includes("noopener")), [], "links to a new tab that keep the opener");
}

// In every scenario: no exception, no console output but the expected warnings, no request the fake server does not
// know, the menu's items and the profile button are there with text, no text of the page is a bare key and every
// control has a name and the focus ring.
function assertBooted(page, { warns = false } = {}) {
  assert.deepEqual(page.errors, []);
  assert.deepEqual(page.console, []);
  assert.deepEqual(page.unrouted, []);
  if (warns) assert.ok(page.warnings.length > 0, "a console warning about the broken file");
  else assert.deepEqual(page.warnings, []);
  assert.deepEqual(page.menu.map((item) => item.screen), Object.keys(MENU_KEYS));
  for (const item of page.menu) assert.ok(item.text.trim(), `menu item ${item.screen} has text`);
  assert.ok(page.profile?.name?.trim(), "the profile button has an accessible name");
  const bare = page.strings.filter((s) => BARE_KEY.test(s.text.trim()));
  assert.deepEqual(bare, [], "texts that are bare keys");
  assertControls(page);
}

// The labels of the menu's items and the profile button's name, from `messages` (with `fallback` for the keys listed
// in `fromFallback`).
function assertMenu(page, messages, { fallback = {}, fromFallback = [] } = {}) {
  const text = (key) => (fromFallback.includes(key) ? fallback[key] : messages[key]);
  for (const item of page.menu) assert.equal(item.text, text(MENU_KEYS[item.screen]), `label of ${item.screen}`);
  assert.equal(page.profile.name, text(PROFILE_KEY), "name of the profile button");
}

function assertEnglish(page) {
  assert.equal(page.lang, "en");
  assertMenu(page, en);
  const allowed = (s) => SPANISH_IN_ENGLISH.some((a) => a.id === s.id && a.kind === s.kind && a.text === s.text);
  assert.deepEqual(page.strings.filter((s) => SPANISH.test(s.text) && !allowed(s)), [], "Spanish text in English");
}

// The bodies of the PUT /api/profile the page sent.
const profilePuts = (page) => page.requests.filter((r) => r.method === "PUT" && r.path === "/api/profile")
  .map((r) => JSON.parse(r.body));

test("saved Spanish wins over an English browser: menu, panels and texts", async () => {
  const page = await bootPage({ saved: "es", languages: ["en-US", "en"] });
  assertBooted(page);
  assert.equal(page.lang, "es");
  assertMenu(page, es);
  const panelIds = SCREENS.map((screen) => `tab-${screen}`);
  assert.deepEqual(page.panels.map((panel) => panel.id).sort(), [...panelIds].sort(),
    "one .tab-panel per screen and no other");
  for (const id of panelIds) assert.equal(page.ids.filter((other) => other === id).length, 1, `one #${id}`);
  assert.deepEqual(page.panels.filter((panel) => !panel.hidden).map((panel) => panel.id), ["tab-conversation"]);
  assert.deepEqual(page.menu.filter((item) => item.current === "page").map((item) => item.screen), ["conversation"]);
  assert.equal(page.profile.current, null, "the profile button is not the current page");
  assert.deepEqual(page.places, IN_THE_COLUMN, "a medium window (1024 px) keeps the session's boxes in the column");
});

test("the locale files are always revalidated, so an update never leaves stale texts", async () => {
  const page = await bootPage({ saved: "es", languages: ["es-ES"] });
  const files = page.requests.filter((r) => r.path.startsWith("/static/locales/"));
  assert.ok(files.some((r) => r.path.endsWith("/index.json")) && files.some((r) => r.path.endsWith("/es.json")));
  for (const request of files) assert.equal(request.cache, "no-cache", request.path);
});

// A text of en.json about one class ("Move “…” up") or one package ("Approve and install …").
const about = (key, title) => en[key].replace("{title}", title);
const aboutPackage = (key, name) => en[key].replace("{name}", name);
// The fake server's classes (support/boot-page.mjs): NestJS's two, pending, and Node.js's three.
const FIRST = "Protect routes by role";
const SECOND = "Validate incoming data";
const READY = "Upload files";
const FAILED = "Cache with Redis";
const ASKING = "Send emails";

test("the menu and the profile button change the screen", async () => {
  const page = await bootPage({ saved: "en", languages: ["en"],
    clicks: [{ screen: "interview" }, { screen: "classes" }, { id: "profile-btn" }] });
  assertBooted(page);
  const intoView = { block: "nearest", inline: "nearest" };
  // Each click leaves the focus on what was clicked: drawing the classes screen does not take it.
  assert.deepEqual(page.steps, [
    { shown: ["tab-interview"], current: ["interview"], scrolled: [{ to: "interview", options: intoView }],
      focus: en["shell.tab_interview"] },
    { shown: ["tab-classes"], current: ["classes"], scrolled: [{ to: "classes", options: intoView }],
      focus: en["shell.tab_classes"] },
    { shown: ["tab-profile"], current: ["profile-btn"], scrolled: [], focus: en["shell.tab_profile"] },
  ]);
  // The classes screen asked for the technologies once and drew every card: the route's controls (named after their
  // class), each state's own and "Start". assertBooted checked that each has a name and the focus ring.
  assert.equal(page.requests.filter((r) => r.method === "GET" && r.path === "/api/technologies").length, 1);
  const names = page.controls.map((control) => control.name);
  for (const name of [about("classes.move_up", FIRST), about("classes.move_down", FIRST),
    about("classes.remove_class_label", FIRST), about("classes.move_down", SECOND),
    about("classes.prepare_label", FIRST), about("classes.prepare_label", SECOND),
    about("classes.prepare_again_label", FAILED), about("classes.remove_class_label", FAILED),
    about("classes.open_class_label", READY), about("classes.open_vscode_label", READY),
    about("classes.open_terminal_label", READY), about("classes.stop_environment_label", READY),
    aboutPackage("classes.approve", "multer"),
    aboutPackage("classes.deny", "multer"), about("classes.remove_class_label", ASKING),
    about("classes.commands_label", READY), about("classes.commands_label", FAILED),
    about("classes.commands_label", ASKING),
    en["classes.request_placeholder"], en["classes.request"], en["classes.rebuild"], en["classes.drop"],
    en["classes.start"]]) {
    assert.ok(names.includes(name), `a control named ${name}`);
  }
  // Only what each state allows: a pending class has no log, a ready one is not prepared again nor removed, one
  // asking for a package waits for the decision.
  for (const name of [about("classes.commands_label", FIRST), about("classes.prepare_label", READY),
    about("classes.prepare_again_label", READY), about("classes.remove_class_label", READY),
    about("classes.prepare_label", ASKING), about("classes.prepare_again_label", ASKING),
    about("classes.open_vscode_label", FAILED), about("classes.open_class_label", FAILED),
    about("classes.open_class_label", FIRST)]) {
    assert.ok(!names.includes(name), `no control named ${name}`);
  }
  // Nothing is preparing and Docker answers: every class that can be prepared can be, now.
  const prepares = page.controls.filter((control) => [about("classes.prepare_label", FIRST),
    about("classes.prepare_label", SECOND), about("classes.prepare_again_label", FAILED)].includes(control.name));
  assert.deepEqual(prepares.map((control) => control.disabled ?? false), [false, false, false]);
  // The route's link to its official page and the package's link to its page open them in a new tab without giving
  // it the page (the opener) nor the referrer; the first is named by its address, the second by the package.
  const links = page.controls.filter((control) => control.tag === "A" && control.in === "technology-list");
  assert.deepEqual(links, [
    { tag: "A", id: null, name: "docs.nestjs.com/guards", ring: true, in: "technology-list",
      href: "https://docs.nestjs.com/guards", target: "_blank", rel: "noopener noreferrer" },
    { tag: "A", id: null, name: "multer", ring: true, in: "technology-list",
      href: "https://www.npmjs.com/package/multer", target: "_blank", rel: "noopener noreferrer" },
  ]);
  // Docker answers: no warning.
  assert.deepEqual(page.strings.filter((s) => s.id === "classes-docker"), []);
});

test("a class card keeps the focus after an action", async () => {
  const page = await bootPage({ saved: "en", languages: ["en"],
    clicks: [{ screen: "classes" }, { label: about("classes.move_down", FIRST) }] });
  assertBooted(page);
  const orders = page.requests.filter((r) => r.method === "PUT" && r.path === "/api/courses/1/order")
    .map((r) => JSON.parse(r.body));
  assert.deepEqual(orders, [{ class_ids: [2, 1] }]);
  // The class went down to the last place, where its ▼ is disabled: the focus goes to the first control of the class
  // that is not, its ▲.
  assert.equal(page.steps[1].focus, about("classes.move_up", FIRST));
});

test("preparing a class repaints every card: no other class of the app can be prepared meanwhile", async () => {
  const page = await bootPage({ saved: "en", languages: ["en"],
    clicks: [{ screen: "classes" }, { label: about("classes.prepare_label", FIRST) }] });
  assertBooted(page);
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/1/prepare").length, 1);
  assert.ok(page.strings.some((s) => s.text === en["classes.status_preparing"].replace("{step}",
    "Setting up the container")), "its status line says its step");
  const names = page.controls.map((control) => control.name);
  // Being prepared, it has a log and neither "Prepare" nor "Remove".
  assert.ok(names.includes(about("classes.commands_label", FIRST)));
  assert.ok(!names.includes(about("classes.prepare_label", FIRST)));
  assert.ok(!names.includes(about("classes.remove_class_label", FIRST)));
  // The other preparable classes, in this course and in Node.js's, are disabled now.
  const prepares = page.controls.filter((control) => [about("classes.prepare_label", SECOND),
    about("classes.prepare_again_label", FAILED)].includes(control.name));
  assert.deepEqual(prepares.map((control) => control.disabled ?? false), [true, true]);
  // Its "Prepare" is gone and its ▲ is disabled (the first class): the focus goes to its ▼.
  assert.equal(page.steps[1].focus, about("classes.move_down", FIRST));
});

test("opening a ready class in VS Code leaves its card as it was, with the focus on the button", async () => {
  const page = await bootPage({ saved: "en", languages: ["en"],
    clicks: [{ screen: "classes" }, { label: about("classes.open_vscode_label", READY) }] });
  assertBooted(page);
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/vscode").length, 1);
  // The card left its busy state: its buttons are enabled again and the focus is back on the one pressed.
  const card = page.controls.filter((control) => [about("classes.open_vscode_label", READY),
    about("classes.open_terminal_label", READY), about("classes.remove_class_label", FAILED)].includes(control.name));
  assert.deepEqual(card.map((control) => control.disabled ?? false), [false, false, false]);
  assert.equal(page.steps[1].focus, about("classes.open_vscode_label", READY));
});

test("stopping a ready class's environment from its card says so and leaves the card as it was", async () => {
  const page = await bootPage({ saved: "en", languages: ["en"],
    clicks: [{ screen: "classes" }, { label: about("classes.stop_environment_label", READY) }] });
  assertBooted(page);
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/environment/stop").length,
    1);
  assert.ok(page.strings.some((s) => s.text === en["classes.environment_stopped"]), "the card says it stopped");
  assert.equal(page.steps[1].focus, about("classes.stop_environment_label", READY));
});

test("a preparation that ends while another card's request is out never leaves its class preparing", async () => {
  // support/boot-page.mjs, raceRoutes: NestJS's second class is being prepared; ▼ on Node.js's route waits; the
  // poll's turn (3 s) finds the class ready and reloads the technologies, and that reload is dropped because ▼'s
  // answer, applied first, is newer.
  const page = await bootPage({ saved: "en", languages: ["en"], race: true,
    clicks: [{ screen: "classes" }, { label: about("classes.move_down", READY) }, { wait: 3600 }] });
  assertBooted(page);
  const asked = (method, path) => page.requests.filter((r) => r.method === method && r.path === path).length;
  assert.deepEqual([asked("GET", "/api/technologies"), asked("GET", "/api/classes/2"),
    asked("PUT", "/api/courses/2/order")], [2, 1, 1], "the screen, one poll turn, the reload and ▼");
  const texts = page.strings.map((s) => s.text);
  assert.ok(!texts.some((text) => text.startsWith(en["classes.status_preparing"].replace("{step}", ""))),
    "no class is still shown preparing");
  assert.ok(texts.includes(en["classes.status_ready"].replace("{folder}", "C:/classes/nestjs/validate-incoming-data")));
  // Nothing is being prepared any more: every preparable class, in both courses, can be prepared again.
  const prepares = page.controls.filter((control) => [about("classes.prepare_label", FIRST),
    about("classes.prepare_again_label", FAILED)].includes(control.name));
  assert.deepEqual(prepares.map((control) => control.disabled ?? false), [false, false]);
});

test("a course that comes back with a class being prepared starts the poll, and never a second one", async () => {
  // support/boot-page.mjs, preparedElsewhere: each ▲▼ brings NestJS's second class being prepared. The first ▼
  // starts the poll; the second, while it runs, must not start another chain: in 3.3 s, one turn and one request.
  const page = await bootPage({ saved: "en", languages: ["en"], preparedElsewhere: true, clicks: [{ screen: "classes" },
    { label: about("classes.move_down", FIRST) }, { label: about("classes.move_down", SECOND) }, { wait: 3300 }] });
  assertBooted(page);
  assert.equal(page.requests.filter((r) => r.method === "PUT" && r.path === "/api/courses/1/order").length, 2);
  assert.equal(page.requests.filter((r) => r.method === "GET" && r.path === "/api/classes/2").length, 1);
  assert.ok(page.strings.some((s) => s.text === en["classes.status_preparing"].replace("{step}", "Writing the class")));
});

test("a Docker problem says why, and no class can be prepared", async () => {
  const reason = "Docker Desktop is not running.";
  const page = await bootPage({ saved: "en", languages: ["en"], docker: reason, clicks: [{ screen: "classes" }] });
  assertBooted(page);
  assert.deepEqual(page.strings.filter((s) => s.id === "classes-docker").map((s) => s.text),
    [en["classes.docker_problem"].replace("{reason}", reason)]);
  const prepares = page.controls.filter((control) => [about("classes.prepare_label", FIRST),
    about("classes.prepare_label", SECOND), about("classes.prepare_again_label", FAILED)].includes(control.name));
  assert.deepEqual(prepares.map((control) => control.disabled ?? false), [true, true, true]);
});

test("saved English: the page is in English", async () => {
  const page = await bootPage({ saved: "en", languages: ["es-ES", "es"] });
  assertBooted(page);
  assertEnglish(page);
});

test("automatic: the browser's language if it has a file, else English", async () => {
  const spanish = await bootPage({ saved: null, languages: ["es-ES", "es"] });
  assertBooted(spanish);
  assert.equal(spanish.lang, "es");
  assertMenu(spanish, es);
  const french = await bootPage({ saved: null, languages: ["fr-FR"] });
  assertBooted(french);
  assertEnglish(french);
});

test("a saved language without a file falls back to the browser's", async () => {
  const page = await bootPage({ saved: "fr", languages: ["es-ES"] });
  assertBooted(page);
  assert.equal(page.lang, "es");
  assertMenu(page, es);
});

test("a broken Spanish file leaves the page in English", async () => {
  const broken = [{ status: 200, text: "{ not json" }, { status: 500, body: { detail: "Internal Server Error" } }];
  for (const answer of broken) {
    const page = await bootPage({ saved: "es", languages: ["es-ES"], routes: { [LOCALE("es.json")]: answer } });
    assertBooted(page, { warns: true });
    assertEnglish(page);
  }
});

test("a key missing from the Spanish file shows in English, the rest in Spanish", async () => {
  const missing = MENU_KEYS.lessons;
  const partial = { ...es };
  delete partial[missing];
  const page = await bootPage({ saved: "es", languages: ["es-ES"],
    routes: { [LOCALE("es.json")]: { status: 200, body: partial } } });
  assertBooted(page);
  assert.equal(page.lang, "es");
  assertMenu(page, es, { fallback: en, fromFallback: [missing] });
});

test("an unreachable profile falls back to the browser's language", async () => {
  const page = await bootPage({ saved: "es", languages: ["es-ES"],
    routes: { "GET /api/profile": { status: 500, body: { detail: "Internal Server Error" } } } });
  assertBooted(page);
  assert.equal(page.lang, "es");
  assertMenu(page, es);
});

test("an unreachable list of locales leaves the page in English", async () => {
  const page = await bootPage({ saved: "es", languages: ["es-ES"],
    routes: { [LOCALE("index.json")]: { status: 500, body: { detail: "Internal Server Error" } } } });
  assertBooted(page, { warns: true });
  assertEnglish(page);
});

test("the language selector saves the choice and reloads only when it changes", async () => {
  const cases = [
    { save: { language: "en" }, sent: "en", reloads: 1 },
    { save: { language: "" }, sent: null, reloads: 1 }, // automatic
    { save: {}, sent: "es", reloads: 0 }, // kept as loaded
  ];
  for (const { save, sent, reloads } of cases) {
    const page = await bootPage({ saved: "es", languages: ["en-US", "en"], save });
    assertBooted(page);
    assert.deepEqual(profilePuts(page).map((body) => body.language), [sent],
      `language sent for ${JSON.stringify(save)}`);
    assert.equal(page.reloads, reloads, `reloads for ${JSON.stringify(save)}`);
  }
});

// --- Hold to talk: the session's microphone, with a fake socket, microphone and recorder (support/fake-media.mjs) ---

const PRESS = { pointer: "pointerdown", x: 300 };
const ARM = { pointer: "pointermove", x: 200 }; // 100 px to the left of the press: releasing now cancels
const RELEASE = { pointer: "pointerup" };
const SPACE_DOWN = { key: "keydown", code: "Space" };
const SPACE_UP = { key: "keyup", code: "Space" };
const ESCAPE = { key: "keydown", code: "Escape" };
const MIC_AT_REST = { phase: "idle", red: false, statusShown: false, recording: false };

// Runs `steps` in a conversation (support/boot-page.mjs, talkThrough) and returns what each "look" step saw, by name.
async function talk(steps, options = {}) {
  const page = await bootPage({ saved: "es", languages: ["es-ES"], talk: { ...options, steps } });
  assertBooted(page);
  return Object.fromEntries(page.talk.map(({ look, ...seen }) => [look, seen]));
}

// Only the keys of `expected`.
function assertSeen(seen, expected, what) {
  assert.deepEqual(Object.fromEntries(Object.keys(expected).map((key) => [key, seen[key]])), expected, what);
}

test("holding the microphone records, and releasing it sends that recording as the turn", async () => {
  const seen = await talk([PRESS, { look: "held" }, RELEASE, { look: "released" }]);
  assertSeen(seen.held, { phase: "recording", red: true, statusShown: true, recording: true, recorders: 1, turns: [] });
  // Outside a class the log does what it always did: no following of the chat in the middle.
  assertSeen(seen.held.class, { practiceMode: "conversation", logLeast: "" });
  assertSeen(seen.released, { ...MIC_AT_REST, busy: true, disabled: true, turns: ["recording 1"] });
});

test("released before the microphone is ready: nothing is recorded nor sent and the button stays at rest", async () => {
  const seen = await talk([{ mic: "slow" }, PRESS, { look: "waiting" }, RELEASE, { mic: "grant" }, { look: "granted" }]);
  assertSeen(seen.waiting, { ...MIC_AT_REST, recorders: 0 });
  assertSeen(seen.granted, { ...MIC_AT_REST, busy: false, disabled: false, recorders: 0, turns: [] });
});

test("two presses while the microphone is on its way make a single recorder", async () => {
  const seen = await talk([{ mic: "slow" }, PRESS, RELEASE, PRESS, { mic: "grant" }, { look: "held" }, RELEASE,
    { look: "released" }]);
  assertSeen(seen.held, { phase: "recording", recording: true, recorders: 1 });
  assertSeen(seen.released, { recorders: 1, turns: ["recording 1"] });
});

test("a recording cancelled by dragging left is neither sent nor counted, and the session is not busy", async () => {
  const seen = await talk([PRESS, ARM, { look: "armed" }, RELEASE, { look: "cancelled" }]);
  assertSeen(seen.armed, { phase: "cancel-armed", red: true, recording: true });
  assertSeen(seen.cancelled, { ...MIC_AT_REST, busy: false, disabled: false, recorders: 1, turns: [] });
});

test("a recording started right after a cancelled one sends only its own audio", async () => {
  // the cancelled recorder hands its audio over after the new one has started
  const seen = await talk([PRESS, { look: "held" }, ARM, RELEASE, PRESS, { look: "again" }, RELEASE, { look: "sent" }]);
  assertSeen(seen.again, { phase: "recording", recording: true, recorders: 2, turns: [] });
  assertSeen(seen.sent, { turns: ["recording 2"] });
});

test("the space bar holds to talk, and Escape drops the recording without sending it", async () => {
  const seen = await talk([SPACE_DOWN, { look: "held" }, ESCAPE, { look: "cancelled" }, SPACE_UP, { look: "released" },
    SPACE_DOWN, { look: "again" }, SPACE_UP, { look: "sent" }]);
  assertSeen(seen.held, { phase: "recording", recording: true, instruction: es["components.mic_release_or_escape"] });
  assertSeen(seen.cancelled, { ...MIC_AT_REST, busy: false, turns: [] });
  assertSeen(seen.released, { ...MIC_AT_REST, busy: false, turns: [] });
  assertSeen(seen.sent, { recorders: 2, turns: ["recording 2"] });
});

test("a recorder that stops by itself sends what it had and leaves the microphone at rest", async () => {
  // held with the space bar: nothing but the recorder ends the hold
  const seen = await talk([SPACE_DOWN, { look: "held" }, { recorder: "stops" }, { look: "stopped" }, SPACE_UP,
    { look: "released" }]);
  assertSeen(seen.held, { phase: "recording", recording: true });
  assertSeen(seen.stopped, { ...MIC_AT_REST, busy: true, turns: ["recording 1"] });
  assertSeen(seen.released, { ...MIC_AT_REST, turns: ["recording 1"] });
});

test("a recorder that cannot start says so, and the microphone goes back to rest without sending", async () => {
  const seen = await talk([PRESS, { look: "failed" }, RELEASE, { look: "released" }], { recorderFails: true });
  assertSeen(seen.failed, { ...MIC_AT_REST, busy: false, recorders: 0, turns: [] });
  assert.deepEqual(seen.released.log.filter((line) => line === es["session.recording_failed"]).length, 1);
  assertSeen(seen.released, { ...MIC_AT_REST, turns: [] });
});

// --- The session on narrow screens (session/layout.js): the tags, the sheet, the help panel and the summary view ---

// What the server sends for a turn: what Whisper heard, and its feedback (`fields`: feedback, pronunciation, error…).
const FLUENCY = { wpm: 110, long_pauses: [], fillers: {} };
const turnHeard = (turn, text) => ({ type: "transcript", turn_id: turn, text, doubtful: [], retry: false, attempt: 1,
  words: text.split(" ").map((word, i) => ({ text: word, start: i, end: i + 0.5, prob: 0.9 })) });
const turnFeedback = (turn, fields) => ({ type: "feedback", turn_id: turn, fluency: FLUENCY, ...fields });
const coach = (corrections) => ({ corrections, warnings: [], variety: [], native_version: "", content: "",
  scores: { grammar: 4, naturalness: 4, clarity: 4 } });
const CORRECTION = { yours: "I has", correct: "I have", natural: "I've got", why: "have" };
const ISSUE = { indices: [1], word: "has", expected_ipa: "hæz", produced_ipa: "hɑs", start: 0, end: 1, meant: null,
  tip: null, categories: [{ id: "vowel", name: "vowel", explanation: "vowel" }] };
const storyHelp = (help) => ({ type: "story", story_id: 1, title: "A bug", category_label: "bug", level: 3, help,
  total: 2, key_points: [{ text: "point", cue: "cue" }], english: "In English", terms: [{ term: "t", meaning: "m" }] });
const PRACTICE_WORDS = { type: "practice_words", words: [{ id: 1, word: "has", display: "has", level: 3,
  produced_ipa: "hɑs", expected_ipa: "hæz", categories: [], source: "session", has_clip: false }] };
const NOT_RECORDING = { recording: false, recorders: 0, turns: [] };

test("narrow ends where the stylesheet's does: 859.5 px is narrow, 860 px is not", async () => {
  // a fractional width (zoom, a pixel ratio other than 1) must not leave the boxes in a column the styles hide
  const almost = await bootPage({ saved: "es", languages: ["es-ES"], width: 859.5 });
  assertBooted(almost);
  assert.deepEqual(almost.places, NARROW_PLACES);
  const medium = await bootPage({ saved: "es", languages: ["es-ES"], width: 860 });
  assertBooted(medium);
  assert.deepEqual(medium.places, IN_THE_COLUMN);
});

test("narrow screens: each turn's tag opens its card alone in the sheet, and crossing 860 px moves the same boxes",
  async () => {
    const page = await bootPage({ saved: "es", languages: ["es-ES"], width: 360, talk: { steps: [
      { look: "start" },
      { receive: storyHelp("full") }, { look: "help full" },
      { focus: { in: "story-box", tag: "SUMMARY" } }, SPACE_DOWN, { look: "space on a summary" }, SPACE_UP,
      { receive: storyHelp("none") }, { look: "help none" },
      { focus: { in: "help-panel", tag: "BUTTON" } }, SPACE_DOWN, { look: "space on the panel's toggle" }, SPACE_UP,
      { click: { in: "help-panel", tag: "BUTTON" } }, { look: "help unfolded" },
      { focus: { in: "story-box", tag: "BUTTON" } }, SPACE_DOWN, { look: "space on show the points" }, SPACE_UP,
      { receive: turnHeard(1, "I has a dog") }, { look: "analyzing" },
      { receive: turnFeedback(1, { feedback: coach([CORRECTION]), pronunciation: { issues: [ISSUE], confirmed: [] } }) },
      { receive: turnHeard(2, "Yes") },
      { receive: turnFeedback(2, { feedback: coach([]), pronunciation: null }) },
      { receive: turnHeard(3, "Maybe") },
      { receive: turnFeedback(3, { feedback: null, pronunciation: null, error: "The Coach failed", raw: "{" }) },
      { look: "summed up" },
      { clickTag: 2 }, { look: "sheet" },
      SPACE_DOWN, { look: "space on the close button" }, SPACE_UP,
      { focus: { in: "feedback-list", tag: "BUTTON" } }, SPACE_DOWN, { look: "space on correct" }, SPACE_UP,
      { resize: 1280 }, { look: "wide" },
      { resize: 360 }, { look: "narrow again" },
      { look: "focus after narrow" },
      { focus: { in: "log", tag: "BUTTON" } }, SPACE_DOWN, { look: "space on a tag" }, SPACE_UP,
      { receive: PRACTICE_WORDS }, { look: "summary" },
      { click: "view-chat" }, { look: "chat" },
    ] } });
    assertBooted(page);
    const seen = Object.fromEntries(page.talk.map(({ look, ...rest }) => [look, rest]));
    const layout = (name) => seen[name].layout;

    assert.deepEqual(page.places, NARROW_PLACES, "where the boxes end up");
    assertSeen(layout("start"), { places: NARROW_PLACES, tags: [], sheetOpen: false, switchShown: false, view: "chat",
      pressed: ["view-chat"] });
    assert.equal(layout("start").help.shown, false, "no help panel without a lesson or a story");

    // The story's help: open with full help (and cues), folded without; the space bar on its controls never records.
    assert.deepEqual(layout("help full").help, { shown: true, open: true, title: es["session.help_story"] });
    assert.deepEqual(layout("help none").help, { shown: true, open: false, title: es["session.help_story"] });
    assertSeen(seen["space on a summary"], NOT_RECORDING);
    assertSeen(seen["space on the panel's toggle"], NOT_RECORDING);
    assert.equal(layout("help unfolded").help.open, true);
    assert.equal(layout("space on show the points").focus, es["round.show_points"]);
    assertSeen(seen["space on show the points"], NOT_RECORDING);

    // A tag under each learner bubble: analyzing until its feedback, then its summary.
    const analyzing = es["session.analyzing"];
    assert.deepEqual(layout("analyzing").tags,
      [{ text: analyzing, shown: true, name: `Ver el feedback: ${analyzing}` }]);
    const summaries = ["1 corrección · 1 sonido", es["session.tag_none"], es["session.tag_failed"]];
    assert.deepEqual(layout("summed up").tags.map((tag) => tag.text), summaries);
    assert.deepEqual(layout("summed up").cards, [true, true, true], "the cards, newest first");

    // The third tag opens the sheet with only that turn's card; the space bar there presses buttons, never records.
    assertSeen(layout("sheet"), { sheetOpen: true, cards: [true, false, false], focus: es["components.close"] });
    assertSeen(seen["space on the close button"], NOT_RECORDING);
    assert.equal(layout("space on the close button").sheetOpen, true);
    assertSeen(seen["space on correct"], NOT_RECORDING);
    assert.equal(layout("space on correct").focus, es["feedback.correct"]);

    // On to wide: the sheet closes, every card shows and the boxes are back in the column, in order.
    assertSeen(layout("wide"), { sheetOpen: false, cards: [true, true, true], places: IN_THE_COLUMN });
    // Back to narrow: the same boxes move again and every bubble still has its tag.
    assertSeen(layout("narrow again"), { sheetOpen: false, cards: [true, true, true], places: NARROW_PLACES });
    assert.deepEqual(layout("narrow again").tags.map((tag) => tag.text), summaries);
    // The focus was in a moved box (on "Correct what I said"): in the closed sheet it is lost, as in a browser.
    assert.equal(layout("focus after narrow").focus, "BODY");
    // The tags are not practice buttons: with the focus on one, the space bar talks.
    assert.equal(layout("space on a tag").focus, `Ver el feedback: ${summaries[0]}`);
    assertSeen(seen["space on a tag"], { recording: true, recorders: 1 });

    // "Practice your words" brings the switch and the summary view; "Chat" goes back to the conversation.
    assertSeen(layout("summary"), { switchShown: true, view: "summary", pressed: ["view-summary"] });
    assertSeen(layout("chat"), { switchShown: true, view: "chat", pressed: ["view-chat"] });
  });

test("narrow screens: a sheet opened while the session ends closes when the start screen comes back", async () => {
  // In a conversation, End waits for "Practice your words" and then `ended`, and the tags can still be tapped
  // meanwhile. Without words and without a report, `ended` goes back to the start screen.
  const TAB = { key: "keydown", code: "Tab" };
  const page = await bootPage({ saved: "es", languages: ["es-ES"], width: 360, talk: { steps: [
    { look: "start" },
    { receive: turnHeard(1, "I has a dog") },
    { click: "end-btn" }, { look: "ending" },
    { clickTag: 0 }, { look: "sheet while ending" },
    { receive: { type: "practice_words", words: [] } },
    { receive: { type: "ended" } }, { look: "back to start" },
    TAB, { look: "tab" },
  ] } });
  assertBooted(page);
  const seen = Object.fromEntries(page.talk.map(({ look, ...rest }) => [look, rest]));
  const layout = (name) => seen[name].layout;

  assertSeen(layout("start"), { practiceShown: true, sheetOpen: false, pageOverflow: "" });
  assertSeen(layout("ending"), { practiceShown: true, status: es["session.ending_conversation"] });
  // While it ends the session stays on screen, and its cards can still be read.
  assertSeen(layout("sheet while ending"), { practiceShown: true, sheetOpen: true, cards: [true],
    pageOverflow: "hidden" });
  // Back on the start screen: the sheet closed, the page scrolls again and no session status is left in the header
  // (the socket is still open: not "Disconnected" either).
  assertSeen(layout("back to start"), { practiceShown: false, sheetOpen: false, cards: [true], pageOverflow: "",
    status: "" });
  // Tab moves the focus as usual: nothing holds it in a sheet that is no longer there.
  assert.equal(seen.tab.keyPrevented, false, "Tab is not swallowed");
});

// --- The class (session/class-panel.js): opened from its card on the classes screen, then the `class` event ---

const b64 = (text) => Buffer.from(text).toString("base64");
const CLASS_EVENT = { type: "class", class_id: 3, title: READY, technology: "node", technology_name: "Node.js",
  section: 0, sections: [
    { title: "Receive a file", parts: 3, try_it: "Add a route that takes one file.",
      body: "Multer reads the form. See [the guide](https://docs.nestjs.com/techniques/file-upload).\n\n"
        + "```js\nconst upload = multer();\n```",
      sources: [{ title: "File upload", url: "https://docs.nestjs.com/techniques/file-upload" },
        { title: "Plain page", url: "http://example.com/plain" }] },
    { title: "Check its size", parts: 1, try_it: null, body: "Limit the size.", sources: [] },
  ],
  activity: { title: "Upload an avatar", brief: "Build **an endpoint** that stores a picture.",
    requirements: ["It accepts PNG files only", "It rejects files over 1 MB"] },
  app_url: "http://localhost:3100", has_app: true };
const OPEN_CLASS = about("classes.open_class_label", READY);
// Her reply to a spoken doubt.
const REPLY_AUDIO = { type: "reply_audio", mime: "audio/wav", audio_b64: b64("reply"), visemes: null };
// A typed doubt (#ask-row), and her reply to one that is only code: no voice.
const ENTER = { key: "keydown", code: "Enter" };
const ASK_TEXT = "How do I read a header?";
const ASK_BOX = { id: "ask-input", text: ASK_TEXT };
const NO_VOICE = { type: "reply_audio", mime: "audio/wav", audio_b64: null, visemes: [] };

// Opens the ready class from its card and runs `steps` (support/boot-page.mjs, talkThrough; `settleBefore`: the
// panel's own requests are answered before the session opens). Returns the page and what each "look" saw, by name.
async function inClass(steps, { width, routes, settleBefore, ...scenario } = {}) {
  const page = await bootPage({ saved: "en", languages: ["en"], width, routes, ...scenario,
    talk: { open: OPEN_CLASS, before: [CLASS_EVENT], settleBefore, steps } });
  assertBooted(page);
  return { page, seen: Object.fromEntries(page.talk.map(({ look, ...rest }) => [look, rest])) };
}

// The parts of the class's voice that were played ("<section>/<index>") and whether each still plays.
const narration = (seen) => seen.audio.filter((audio) => audio.text.startsWith("speech "))
  .map((audio) => ({ part: audio.text.slice("speech ".length), playing: audio.playing }));

test("a class opens from its card with its panel above the chat, and Next takes him to the activity", async () => {
  const { page, seen } = await inClass([
    { look: "opened" },
    { focus: "class-next" }, SPACE_DOWN, { look: "space on next" }, SPACE_UP,
    { click: "class-next" }, { look: "second" },
    { click: "class-next" }, { look: "activity" },
    { audio: "ends" }, { look: "activity read" },
    { click: "class-prev" }, { look: "back" },
    { click: "class-prev" }, { look: "first again" },
  ], { width: 1280 });
  const { opened } = seen;

  // "Open the class" on the card started the class, and its panel is right above the chat.
  assert.deepEqual(opened.started, { type: "start", mode: "class", class: { id: 3 } });
  assert.deepEqual(opened.layout.places["class-box"], { place: "top", in: "practice" });
  assert.equal(opened.class.beforeLog, true, "right above the log");
  // Its least height above the chat is its fixed parts (none without layout) plus a readable body (96 px).
  assert.equal(opened.class.leastHeight, "96px");
  // The panel and the log are in the middle of the chat column, the part that scrolls in a short window; the talk bar
  // and the ask row are not, so they stay in view.
  assert.deepEqual(opened.class.inMiddle, { box: true, log: true, talk: false, ask: false });
  // Her opening greeting is not followed (the class opens at the panel's title): the log's least height is untouched.
  assertSeen(opened.class, { practiceMode: "class", logLeast: "" });
  assertSeen(opened.class, { filled: true, mode: en["session.mode_class"], topic: READY, listen: en["class.listen"],
    prevDisabled: true, nextDisabled: false });
  for (const text of ["Section 1 of 2", "Receive a file", "Multer reads the form.", "const upload = multer();",
    en["class.try_it"], "Add a route that takes one file.", en["class.sources"], "File upload",
    "http://example.com/plain", en["class.open_vscode"]]) {
    assert.ok(opened.class.text.includes(text), `the first section shows ${text}`);
  }
  assert.ok(!opened.class.text.includes("Upload an avatar"), "the activity is not shown yet");
  assert.deepEqual(opened.speechAsked, [], "nothing is read aloud until he asks");

  // The space bar on a button of the panel presses it: it never talks.
  assertSeen(seen["space on next"], NOT_RECORDING);
  assert.equal(seen["space on next"].keyPrevented, false);

  // Next tells the session where he is; the last section's Next opens the activity, which she reads by herself.
  assert.deepEqual(seen.second.sections, [1]);
  assert.ok(seen.second.class.text.includes("Section 2 of 2") && seen.second.class.text.includes("Check its size"));
  assert.ok(!seen.second.class.text.includes(en["class.try_it"]), "a section without try_it has no note");
  assertSeen(seen.second.class, { prevDisabled: false, nextDisabled: false });
  assert.deepEqual(seen.second.speechAsked, []);
  const { activity } = seen;
  assert.deepEqual(activity.sections, [1, 2]);
  for (const text of [en["class.activity"], "Upload an avatar", "an endpoint", "stores a picture.",
    en["class.requirements"], "It accepts PNG files only", "It rejects files over 1 MB"]) {
    assert.ok(activity.class.text.includes(text), `the activity shows ${text}`);
  }
  assertSeen(activity.class, { prevDisabled: false, nextDisabled: true, listen: en["class.stop_listening"] });
  assert.deepEqual(activity.speechAsked, ["2/0"], "the activity's brief, its only part");
  assert.deepEqual(narration(activity), [{ part: "2/0", playing: true }]);
  // Once read, Listen is back and nothing else is asked for.
  assertSeen(seen["activity read"].class, { listen: en["class.listen"] });
  assert.deepEqual(seen["activity read"].speechAsked, ["2/0"]);
  // Previous goes back, and tells the session too.
  assert.deepEqual(seen.back.sections, [1, 2, 1]);
  assert.ok(seen.back.class.text.includes("Section 2 of 2"));
  assert.deepEqual(seen["first again"].sections, [1, 2, 1, 0]);

  // Its links (in the body and the sources) open the official pages in a new tab without giving them the page; an
  // address that is not https shows as text. assertBooted checked their names and focus rings.
  const links = page.controls.filter((control) => control.tag === "A" && control.in === "class-box");
  assert.deepEqual(links.map(({ name, href, target, rel }) => ({ name, href, target, rel })), [
    { name: "the guide", href: "https://docs.nestjs.com/techniques/file-upload", target: "_blank",
      rel: "noopener noreferrer" },
    { name: "File upload", href: "https://docs.nestjs.com/techniques/file-upload", target: "_blank",
      rel: "noopener noreferrer" },
  ]);
});

test("narrow screens: the class panel is in the help panel, open, and its buttons are pressed by the space bar",
  async () => {
    const failure = "Docker Desktop is not running.";
    const { page, seen } = await inClass([
      { look: "opened" },
      { focus: "class-listen" }, SPACE_DOWN, { look: "space on listen" }, SPACE_UP,
      { click: "class-vscode" }, { look: "vscode failed" },
    ], { width: 360, routes: { "POST /api/classes/3/vscode": { status: 503, body: { detail: failure } } } });
    assert.deepEqual(seen.opened.layout.places["class-box"], { place: "help", in: "help-panel" });
    assert.deepEqual(seen.opened.layout.help, { shown: true, open: true, title: en["session.help_class"] });
    assertSeen(seen["space on listen"], NOT_RECORDING);
    assert.equal(seen["space on listen"].keyPrevented, false);
    // "Open in VS Code" asks for the same as the card's, and its failure shows in the panel.
    assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/vscode").length, 1);
    assert.ok(seen["vscode failed"].class.text.includes(failure), "the reason shows in the panel");
  });

test("Listen reads the section part by part, asking for each next part while one plays", async () => {
  const { page, seen } = await inClass([
    { click: "class-listen" }, { look: "first part" },
    { audio: "ends" }, { look: "second part" },
    { audio: "ends" }, { look: "third part" },
    { audio: "ends" }, { look: "read" },
    { click: "class-listen" }, { look: "again" },
    { click: "class-listen" }, { look: "stopped" },
    { click: "class-vscode" }, { look: "vscode" },
    { click: "class-terminal" }, { look: "terminal" },
  ]);
  assert.deepEqual(seen["first part"].speechAsked, ["0/0", "0/1"]);
  assert.deepEqual(narration(seen["first part"]), [{ part: "0/0", playing: true }]);
  assert.equal(seen["first part"].class.caption, "Spoken part 0/0");
  assert.equal(seen["first part"].class.listen, en["class.stop_listening"]);
  assert.deepEqual(seen["second part"].speechAsked, ["0/0", "0/1", "0/2"]);
  assert.deepEqual(narration(seen["second part"]), [{ part: "0/0", playing: false }, { part: "0/1", playing: true }]);
  assert.equal(seen["second part"].class.caption, "Spoken part 0/1");
  assert.deepEqual(seen["third part"].speechAsked, ["0/0", "0/1", "0/2"], "the section has three parts");
  assert.deepEqual(narration(seen["third part"]).at(-1), { part: "0/2", playing: true });
  assert.equal(seen["third part"].class.caption, "Spoken part 0/2");
  assert.equal(seen.read.class.listen, en["class.listen"]);
  assert.equal(seen.read.class.caption, null);
  assert.deepEqual(narration(seen.read).filter((part) => part.playing), []);
  // Listen again starts over; pressing it while she reads stops her.
  assert.deepEqual(seen.again.speechAsked.slice(3), ["0/0", "0/1"]);
  assert.deepEqual(narration(seen.again).at(-1), { part: "0/0", playing: true });
  assert.equal(seen.again.class.caption, "Spoken part 0/0");
  assert.equal(seen.again.class.listen, en["class.stop_listening"]);
  assert.equal(seen.stopped.class.listen, en["class.listen"]);
  assert.equal(seen.stopped.class.caption, null);
  assert.deepEqual(narration(seen.stopped).filter((part) => part.playing), []);
  assert.deepEqual(seen.stopped.sections, [], "listening tells the session nothing");
  // "Open in VS Code" and "Open the terminal" in the panel ask for the same as the card's, and a success leaves no message.
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/vscode").length, 1);
  assert.equal(seen.vscode.class.text, seen.stopped.class.text);
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/terminal").length, 1);
  assert.equal(seen.terminal.class.status, null);
  assert.equal(seen.terminal.class.text, seen.stopped.class.text);
});

// What stops her reading, each tried twice when it can be: while the first part is still on its way (it never plays
// once it arrives), and while it plays with the next part on its way (it stops, and the next part never plays).
const INTERRUPTIONS = [
  { what: "he starts talking", steps: [PRESS], undo: [ESCAPE, RELEASE] },
  { what: "he changes section", steps: [{ click: "class-next" }], undo: [{ click: "class-prev" }] },
  { what: "her reply arrives", steps: [{ receive: REPLY_AUDIO }], undo: [] },
  // A typed doubt makes the session busy until her reply: a voiceless one frees "Ask" for the second try.
  { what: "he sends a typed doubt", steps: [{ type: ASK_BOX }, { click: "ask-send" }], undo: [{ receive: NO_VOICE }] },
  { what: "he ends the session", steps: [{ click: "end-btn" }], undo: null },
];

for (const { what, steps, undo } of INTERRUPTIONS) {
  test(`the class's voice stops, and what was on its way never plays, when ${what}`, async () => {
    const onItsWay = undo ? [{ speech: "hold" }, { click: "class-listen" }, ...steps, { speech: "answer" },
      { look: "first part dropped" }, ...undo] : [{ speech: "hold" }];
    const { seen } = await inClass([...onItsWay,
      { click: "class-listen" }, { speech: "answer" }, { look: "playing" },
      ...steps, { speech: "answer" }, { look: "stopped" }]);
    if (undo) {
      const dropped = seen["first part dropped"];
      assert.deepEqual(dropped.speechAsked, ["0/0"], "the first part was asked for");
      assert.deepEqual(narration(dropped), [], "and never played");
      assert.equal(dropped.class.caption, null);
      assert.equal(dropped.class.listen, en["class.listen"]);
    }
    const asked = seen.playing.speechAsked.length;
    assert.deepEqual(seen.playing.speechAsked.slice(-2), ["0/0", "0/1"], "the next part is on its way");
    assert.deepEqual(narration(seen.playing), [{ part: "0/0", playing: true }]);
    assert.equal(seen.playing.class.caption, "Spoken part 0/0");
    assert.deepEqual(narration(seen.stopped), [{ part: "0/0", playing: false }], "stopped, and the next never plays");
    assert.equal(seen.stopped.class.caption, null);
    assert.equal(seen.stopped.speechAsked.length, asked, "nothing else is asked for");
    assert.equal(seen.stopped.class.listen, en["class.listen"]);
    if (what === "her reply arrives") {
      assert.deepEqual(seen.stopped.audio.at(-1), { text: "reply", playing: true }, "her reply plays");
    }
    if (what === "he ends the session") assert.equal(seen.stopped.layout.status, en["session.ending_class"]);
    if (what === "he sends a typed doubt") assert.equal(seen.stopped.asks.length, 2, "both doubts were sent");
  });
}

// --- Her voice and the panel's buttons while he records, and the learner's app in the panel ---

test("while he records, she reads nothing: not the section, not the activity", async () => {
  const { seen } = await inClass([
    PRESS, { click: "class-listen" }, { look: "listen while recording" },
    { click: "class-next" }, { click: "class-next" }, { look: "activity while recording" },
    ESCAPE, RELEASE,
  ]);
  assert.deepEqual(seen["listen while recording"].speechAsked, [], "Listen asks for nothing");
  assert.equal(seen["listen while recording"].class.listen, en["class.listen"]);
  assert.deepEqual(seen["activity while recording"].speechAsked, [], "nor does the activity read itself");
  assert.deepEqual(narration(seen["activity while recording"]), []);
});

test("Open in VS Code keeps the focus while it waits, so the space bar never talks", async () => {
  const { page, seen } = await inClass([
    { focus: "class-vscode" }, { click: "class-vscode" }, { look: "waiting", now: true },
    SPACE_DOWN, { look: "space while waiting", now: true }, SPACE_UP,
    { wait: 400 }, { look: "done" },
  ], { slowVscode: 300 });
  assert.equal(seen.waiting.class.vscodeBusy, "true");
  assert.equal(seen.waiting.class.focus, "class-vscode", "the focus stays on the button");
  assertSeen(seen["space while waiting"], NOT_RECORDING);
  assert.equal(seen["space while waiting"].class.focus, "class-vscode");
  assert.equal(seen.done.class.vscodeBusy, null, "and it is free again");
  assert.equal(seen.done.class.focus, "class-vscode");
  assert.equal(page.requests.filter((r) => r.method === "POST" && r.path === "/api/classes/3/vscode").length, 1);
});

const APP_POSTS = (page, what) => page.requests.filter((r) => r.method === "POST"
  && r.path === `/api/classes/3/${what}`).length;
// A little over the poll's two seconds.
const POLL_TURN = { wait: 2300 };

test("Start your app shows its link and output, polls while it runs, and stops polling when the session ends",
  async () => {
    const { page, seen } = await inClass([
      { look: "opened" },
      { click: "class-app-toggle" }, { look: "started" },
      { click: "class-app-output" }, { look: "output shown" },
      POLL_TURN, { look: "polled" },
      { click: "class-app-output" }, { look: "output hidden" },
      { click: "end-btn" }, { look: "ended" },
      POLL_TURN, { look: "later" },
    ]);
    // "Your app" is one row (a group named after it): its state, Start or Stop, "Stop the environment" and the button
    // that shows the output, which opens under the row, closed at first.
    const row = { row: ["P", "class-app-toggle", "class-env-stop", "class-app-output"], group: en["class.your_app"] };
    assert.equal(seen.opened.appAsked, 1, "the panel asks once what state it is in");
    assert.deepEqual(seen.opened.class.app, { text: en["class.app_stopped"], toggle: en["class.app_start"],
      link: null, note: null, output: "", envStop: true, ...row, outputOpen: false, outputExpanded: "false" });
    assert.equal(APP_POSTS(page, "app/start"), 1);
    assert.deepEqual(seen.started.class.app, { text: `${en["class.app_running"]} http://localhost:3100`,
      toggle: en["class.app_stop"],
      link: { href: "http://localhost:3100", target: "_blank", rel: "noopener noreferrer" }, note: null,
      output: "Nest application successfully started", envStop: true, ...row, outputOpen: false,
      outputExpanded: "false" });
    assertSeen(seen["output shown"].class.app, { outputOpen: true, outputExpanded: "true" });
    assertSeen(seen["output hidden"].class.app, { outputOpen: false, outputExpanded: "false" });
    assert.ok(seen.polled.appAsked > seen.started.appAsked, "it asks again while the app runs");
    assert.equal(seen.later.appAsked, seen.ended.appAsked, "and no more once the session ended");
  });

test("the app poll never has two requests out: a slow answer is waited for", async () => {
  // support/boot-page.mjs, appRoutes: every question after the first takes 3.5 s, longer than two turns of the poll.
  const { seen } = await inClass([
    { click: "class-app-toggle" }, { look: "started" },
    POLL_TURN, { look: "first turn", now: true },
    POLL_TURN, { look: "second turn", now: true },
  ], { appPoll: { hangMs: 3500 } });
  assert.equal(seen["first turn"].appAsked, seen.started.appAsked + 1, "the first turn asks");
  assert.equal(seen["second turn"].appAsked, seen["first turn"].appAsked, "the next turn waits for that answer");
});

test("a poll that fails shows the server's reason, and the next one that works clears it", async () => {
  const detail = "Docker no responde.";
  const { seen } = await inClass([
    { click: "class-app-toggle" }, { look: "started" },
    POLL_TURN, { look: "failed", now: true },
    { wait: 2000 }, { look: "recovered", now: true },
  ], { appPoll: { failSecond: detail } }); // the panel's own question is the first; the poll's first one fails
  assert.ok(!seen.started.class.text.includes(detail));
  assert.ok(seen.failed.class.text.includes(detail), "the reason shows");
  assert.equal(seen.failed.class.status, detail, "in red: the app was running");
  assert.equal(seen.failed.class.app.toggle, en["class.app_stop"], "the app is still shown as running");
  assert.ok(!seen.recovered.class.text.includes(detail), "an answer that works clears it");
});

test("Stop your app goes back to Start, and nothing is asked for any more", async () => {
  const { page, seen } = await inClass([
    { click: "class-app-toggle" }, { look: "running" }, { click: "class-app-toggle" }, { look: "stopped" },
    POLL_TURN, { look: "later" },
  ]);
  assert.equal(APP_POSTS(page, "app/stop"), 1);
  assert.equal(seen.stopped.class.app.toggle, en["class.app_start"]);
  assert.equal(seen.stopped.class.app.text, en["class.app_stopped"]);
  assert.equal(seen.later.appAsked, seen.stopped.appAsked, "a stopped app is not polled");
});

test("a busy port shows the server's reason in the panel, and the app stays stopped", async () => {
  const detail = "El puerto 3100 está ocupado.";
  const { seen } = await inClass([{ click: "class-app-toggle" }, { look: "busy" }],
    { routes: { "POST /api/classes/3/app/start": { status: 409, body: { detail } } } });
  assert.ok(seen.busy.class.text.includes(detail), "the reason shows as written");
  assert.equal(seen.busy.class.app.toggle, en["class.app_start"]);
  assert.equal(seen.busy.class.status, detail, "an action's failure is red, in the panel's status line");
});

test("opening a class with Docker stopped shows the app stopped with the reason as a note, not as an error",
  async () => {
    const detail = "Docker is not running: open Docker Desktop and try again.";
    const { seen } = await inClass([{ look: "opened" }, POLL_TURN, { look: "later" }],
      { routes: { "GET /api/classes/3/app": { status: 503, body: { detail } } } });
    // He never touched the app: its row says it is stopped and why, and the panel's red status line stays hidden.
    assertSeen(seen.opened.class.app, { text: `${en["class.app_stopped"]}${detail}`, note: detail,
      toggle: en["class.app_start"], link: null });
    assert.equal(seen.opened.class.status, null, "no red error");
    assert.equal(seen.opened.appAsked, 1);
    assert.equal(seen.later.appAsked, 1, "a stopped app is not polled");
  });

test("a class opened with its app already running polls it, though the panel came before the session", async () => {
  // The server sends `class` before `session`: the panel's first question may be answered before the session opens.
  const { seen } = await inClass([{ look: "opened" }, POLL_TURN, { look: "polled" }],
    { settleBefore: true, appPoll: { running: true } });
  assert.equal(seen.opened.class.app.toggle, en["class.app_stop"]);
  assert.equal(seen.opened.appAsked, 1);
  assert.ok(seen.polled.appAsked > seen.opened.appAsked, "it asks again while the app runs");
});

test("Stop the environment stops the app and says nothing else", async () => {
  const { page, seen } = await inClass([
    { click: "class-app-toggle" }, { look: "running" }, { click: "class-env-stop" }, { look: "environment stopped" },
  ]);
  assert.equal(APP_POSTS(page, "environment/stop"), 1);
  assert.equal(seen["environment stopped"].class.app.text, en["class.app_stopped"]);
  assert.equal(seen["environment stopped"].class.app.toggle, en["class.app_start"]);
});

// --- The typed doubts of a class (#ask-row) and her answers in markdown ---

test("a class: Enter sends the typed doubt, Shift+Enter does not, and she answers in markdown", async () => {
  const code = "Use `@Headers()`.\n\n```ts\n@Get()\nfind(@Headers('x') h) {}\n```\n<script>boom()</script>";
  const { seen } = await inClass([
    { look: "opened" },
    { focus: "ask-input" }, { type: ASK_BOX }, { look: "typed" },
    { ...ENTER, shift: true }, { look: "shift enter" },
    ENTER, { look: "sent" },
    { receive: { type: "reply_text", text: code, face: "neutral" } },
    { look: "answered, still busy" },
    { look: "audios before" },
    { receive: NO_VOICE },
    { look: "no voice" },
    { type: { id: "ask-input", text: "   " } }, { look: "blank" },
  ]);
  const ask = (name) => seen[name].ask;
  assert.equal(ask("opened").shown, true);
  assert.equal(ask("opened").sendDisabled, true, "nothing to send yet");
  assert.equal(ask("opened").sendName, en["session.ask_send"]);
  assert.equal(ask("opened").inputName, en["session.ask_label"]);
  assert.equal(ask("opened").maxLength, 2000, "the server's limit: a longer paste is cut, never lost");
  assert.equal(ask("typed").sendDisabled, false);
  assert.deepEqual(seen["shift enter"].asks, [], "Shift+Enter sends nothing");
  assert.equal(ask("shift enter").value, ASK_TEXT);

  // Enter sends the doubt: his bubble, the box empty, and neither Ask nor the microphone until her voice arrives.
  assert.deepEqual(seen.sent.asks, [{ type: "ask", text: ASK_TEXT }]);
  assert.equal(ask("sent").lastText, ASK_TEXT);
  assert.equal(ask("sent").value, "");
  assert.equal(ask("sent").sendDisabled, true);
  assert.equal(seen.sent.busy, true);
  assert.equal(seen.sent.disabled, true, "the microphone");
  assert.equal(seen.sent.log.filter((line) => line === ASK_TEXT).length, 1);
  // His bubble, unlike her opening greeting, is followed: the log holds it whole (without layout, its least height).
  assertSeen(seen.opened.class, { logLeast: "" });
  assertSeen(seen.sent.class, { logLeast: "128px" });
  assert.deepEqual(seen.sent.turns, [], "a typed doubt is not a recording");

  // A code block is a pre with its text; nothing is HTML, not even what looks like it.
  const answer = ask("answered, still busy");
  assert.ok(answer.lastTags.includes("PRE"), "the code block is a pre");
  assert.ok(answer.lastText.includes("find(@Headers('x') h) {}"));
  assert.ok(answer.lastText.includes("<script>boom()</script>"), "as text");
  assert.ok(!answer.lastTags.includes("SCRIPT"));
  assert.equal(seen["answered, still busy"].busy, true);

  // Without audio nothing plays, and she lets him talk and ask again.
  assert.equal(seen["no voice"].audio.length, seen["audios before"].audio.length, "no audio was made");
  assert.equal(seen["no voice"].busy, false);
  assert.equal(seen["no voice"].disabled, false);
  assert.equal(ask("blank").sendDisabled, true, "a blank doubt cannot be sent");
});

test("a class: while a correction is pending the doubt cannot be sent, until the corrected feedback arrives", async () => {
  const { seen } = await inClass([
    { receive: turnHeard(1, "I has a dog") },
    { receive: turnFeedback(1, { feedback: coach([CORRECTION]), pronunciation: null }) },
    { receive: NO_VOICE },
    { type: ASK_BOX }, { look: "can ask" },
    { click: { in: "feedback-list", tag: "BUTTON" } },
    { type: { id: "correction-text", text: "I have a dog" } },
    { clickText: en["correction.submit_reply"] }, { look: "sent correction" },
    { receive: { type: "transcript_corrected", turn_id: 1, text: "I have a dog", retry: false, attempt: 1,
      words: turnHeard(1, "I have a dog").words } },
    { receive: { type: "reply_text", text: "Good.", face: "neutral", replaces: true } },
    { receive: NO_VOICE },
    { look: "answered, feedback pending" },
    { receive: { ...turnFeedback(1, { feedback: coach([]), pronunciation: null }), corrected: true, changes: [] } },
    { look: "feedback back" },
  ], { width: 360 }); // narrow: the fake page has no layout to scroll the feedback column by
  assert.equal(seen["can ask"].ask.sendDisabled, false);
  assert.equal(seen["sent correction"].ask.sendDisabled, true);
  assert.equal(seen["answered, feedback pending"].busy, false);
  assert.equal(seen["answered, feedback pending"].ask.sendDisabled, true, "the Coach has not redone the turn yet");
  assert.equal(seen["feedback back"].ask.sendDisabled, false);
});

test("a class: after a typed doubt the spoken turn before it can no longer be corrected", async () => {
  // The server refuses it (the doubt is now her last exchange): the page never offers it, also when the spoken turn's
  // feedback arrives after the doubt. A later spoken turn can be corrected as usual.
  const { seen } = await inClass([
    { receive: turnHeard(1, "I has a dog") },
    { receive: turnFeedback(1, { feedback: coach([CORRECTION]), pronunciation: null }) },
    { receive: NO_VOICE },
    { look: "feedback in" },
    { focus: "ask-input" }, { type: ASK_BOX }, ENTER, { look: "asked" },
    { receive: NO_VOICE },
    { receive: turnHeard(2, "Yes I has") },
    { receive: NO_VOICE },
    { focus: "ask-input" }, { type: ASK_BOX }, ENTER,
    { receive: turnFeedback(2, { feedback: coach([CORRECTION]), pronunciation: null }) },
    { look: "late feedback" },
    { receive: NO_VOICE },
    { receive: turnHeard(3, "Maybe") },
    { receive: turnFeedback(3, { feedback: coach([]), pronunciation: null }) },
    { look: "next turn" },
  ], { width: 360 }); // narrow: the fake page has no layout to scroll the feedback column by
  assert.equal(seen["feedback in"].correctButtons, 1);
  assert.equal(seen.asked.correctButtons, 0, "the doubt took the button away");
  assert.equal(seen["late feedback"].correctButtons, 0, "a feedback that arrives after the doubt has none");
  assert.equal(seen["late feedback"].asks.length, 2);
  assert.equal(seen["next turn"].correctButtons, 1, "the next spoken turn has it");
});

test("a class: after a reply without voice, Replay audio is off and never plays her earlier answer", async () => {
  const { seen } = await inClass([
    { receive: REPLY_AUDIO }, { look: "voiced" },
    { receive: NO_VOICE }, { look: "voiceless" },
    { click: "replay-btn" }, { look: "replay pressed" },
  ]);
  assert.equal(seen.voiced.replayDisabled, false);
  assert.deepEqual(seen.voiced.audio.at(-1), { text: "reply", playing: true });
  assert.equal(seen.voiceless.replayDisabled, true);
  assert.deepEqual(seen.voiceless.audio.filter((audio) => audio.playing), [], "her earlier answer stops");
  assert.deepEqual(seen["replay pressed"].audio.filter((audio) => audio.playing), [], "and is not played again");
});

test("outside a class the ask row is hidden", async () => {
  const seen = await talk([{ look: "conversation" }]);
  assert.equal(seen.conversation.ask.shown, false);
  assert.equal(seen.conversation.class.questionsBarShown, false);
});

test("class, questions and feedback sections can each be collapsed and expanded", async () => {
  const { seen } = await inClass([
    { look: "initial" },
    { click: "class-collapse" }, { look: "class collapsed" },
    { focus: "class-collapse" }, SPACE_DOWN, { look: "space on class collapse", now: true }, SPACE_UP,
    { click: "class-collapse" }, { look: "class expanded" },
    { click: "questions-toggle" }, { look: "questions collapsed" },
    { focus: "questions-toggle" }, SPACE_DOWN, { look: "space on questions toggle", now: true }, SPACE_UP,
    { focus: "class-next" }, SPACE_DOWN, { look: "space while questions collapsed", now: true }, SPACE_UP,
    { click: "questions-toggle" }, { look: "questions expanded" },
    { click: "feedback-collapse" }, { look: "feedback collapsed" },
    { focus: "feedback-collapse" }, SPACE_DOWN, { look: "space on feedback collapse", now: true }, SPACE_UP,
    { click: "feedback-collapse" }, { look: "feedback expanded" },
  ]);
  assertSeen(seen.initial.class, {
    collapsed: false, collapseExpanded: "true",
    questions: "open", questionsBarShown: true, questionsExpanded: "true",
    feedback: "open", feedbackRailShown: false, feedbackExpanded: "true", feedbackBodyHidden: false,
  });
  assert.ok(seen.initial.class.leastHeight);

  assertSeen(seen["class collapsed"].class, { collapsed: true, collapseExpanded: "false", leastHeight: "" });
  assertSeen(seen["space on class collapse"], NOT_RECORDING);
  assertSeen(seen["class expanded"].class, { collapsed: false, collapseExpanded: "true" });
  assert.ok(seen["class expanded"].class.leastHeight);

  assertSeen(seen["questions collapsed"].class, { questions: "collapsed", questionsExpanded: "false" });
  assertSeen(seen["space on questions toggle"], NOT_RECORDING);
  assertSeen(seen["space while questions collapsed"], NOT_RECORDING);
  assertSeen(seen["questions expanded"].class, { questions: "open", questionsExpanded: "true" });

  assertSeen(seen["feedback collapsed"].class, {
    feedback: "collapsed", feedbackRailShown: true, feedbackExpanded: "false", feedbackBodyHidden: true,
  });
  assertSeen(seen["space on feedback collapse"], NOT_RECORDING);
  assertSeen(seen["feedback expanded"].class, {
    feedback: "open", feedbackRailShown: false, feedbackExpanded: "true", feedbackBodyHidden: false,
  });
});

test("a class: Evaluate runs in background, speaks verdict, unlocks solution when passed, and loads lazily", async () => {
  const { page, seen } = await inClass([
    { look: "initial" },
    { click: "class-evaluate" }, { look: "evaluating" },
    { wait: 2100 }, { look: "reviewing" },
    { wait: 2100 }, { look: "passed" },
    { click: "class-solution-toggle" }, { look: "solution open" },
    { click: "class-solution-toggle" }, { look: "solution hidden" },
    { click: "end-btn" },
    { receive: { type: "practice_words", words: [] } },
    { receive: { type: "ended" } },
    { look: "after end" },
  ], { width: 1280, evalFlow: "pass", settleBefore: true });

  assert.ok(seen.evaluating.class.text.includes("Running tests"));
  assert.equal(seen.evaluating.class.evalProgress.shown, true);
  assert.equal(seen.evaluating.class.evalProgress.value, "50");
  assert.ok(seen.reviewing.class.text.includes("The instructor reviews your code"));
  assert.equal(seen.reviewing.class.evalProgress.shown, true);
  assert.equal(seen.reviewing.class.evalProgress.value, "75");
  assert.ok(seen.reviewing.class.evalProgress.text.includes("cat src/upload.controller.ts"));
  assert.equal(seen.passed.class.evalProgress.shown, false);
  assert.ok(seen.passed.class.text.includes("Clean upload handler"));
  assert.ok(seen.passed.class.text.includes("4/5"));
  assert.equal(seen.passed.class.caption, "Great work! All checks passed with 4 out of 5.");
  assert.ok(seen.passed.audio.some((a) => a.text === "verdict 11" && a.playing));
  assert.ok(seen["solution open"].class.text.includes("src/upload.controller.ts"));
  assert.ok(seen["solution open"].class.text.includes("export class UploadController {}"));
  assert.equal(page.requests.filter((r) => r.method === "GET" && r.path === "/api/classes/3/solution").length, 1);
  assert.equal(seen["solution hidden"].class.solutionToggleShown, true);
  assert.ok(seen["solution hidden"].class.text.includes(en["class.solution_show"]));
  assert.equal(page.requests.filter((r) => r.method === "GET" && r.path === "/api/technologies").length, 2,
    "ending a class session refreshes the Classes tab automatically");
});

test("a class: score 3 keeps solution locked and already-passed class loads saved review silently", async () => {
  const capped = await inClass([
    { click: "class-evaluate" },
    { wait: 4200 },
    { look: "capped" },
  ], { evalFlow: "capped", settleBefore: true });
  assert.ok(capped.seen.capped.class.text.includes("Missing 400 validation check."));
  assert.ok(capped.seen.capped.class.text.includes("3/5"));
  assert.equal(capped.seen.capped.class.solutionToggleShown, false);
  assert.ok(capped.seen.capped.audio.some((a) => a.text === "verdict 12" && a.playing));

  const saved = await inClass([{ look: "opened" }], { evalFlow: "already_passed", settleBefore: true });
  assert.ok(saved.seen.opened.class.text.includes("Previously passed review."));
  assert.equal(saved.seen.opened.class.solutionToggleShown, true);
  assert.equal(saved.seen.opened.audio.some((a) => a.text.startsWith("verdict")), false);
});

test("Classes tab shows passed checkmark, score tag, collapsible review and gated reference solution", async () => {
  const page = await bootPage({
    saved: "en",
    languages: ["en"],
    classesReview: true,
    clicks: [
      { screen: "classes" },
      { label: about("classes.review_details_label", READY) },
      { label: about("classes.solution_details_label", READY) },
      { label: about("classes.review_details_label", "Handle queues") },
    ],
  });
  assertBooted(page);
  const names = page.controls.map((control) => control.name);
  assert.ok(names.includes(about("classes.review_details_label", READY)));
  assert.ok(names.includes(about("classes.solution_details_label", READY)));
  assert.ok(names.includes(about("classes.review_details_label", "Handle queues")));
  assert.ok(!names.includes(about("classes.solution_details_label", "Handle queues")),
    "ready class with score 3 must not show reference solution");

  const texts = page.strings.map((s) => s.text);
  assert.ok(texts.some((text) => text.startsWith("✓ ") && text.includes(READY)));
  assert.ok(texts.includes("4/5"));
  assert.ok(texts.includes("3/5"));
  assert.ok(texts.includes("Strong passed evaluation."));
  assert.ok(texts.includes("export class UploadController {}"));
  assert.ok(texts.includes("Needs error filter."));
});

test("Pronunciation tab translates neutral sound status codes in English and Spanish", async () => {
  const soundsPayload = {
    words: [],
    sounds: [
      { category: "th", name: "th /θ/", words: 2, pending: 2, avg_level: 4.5, status: "weak" },
      { category: "short_i", name: "short i /ɪ/", words: 2, pending: 1, avg_level: 14.0, status: "improving" },
      { category: "v_b", name: "v / b", words: 1, pending: 0, avg_level: 20.0, status: "mastered" },
    ],
  };
  for (const [saved, expected] of [
    ["en", ["weak", "improving", "mastered"]],
    ["es", ["flojo", "mejorando", "dominado"]],
  ]) {
    const page = await bootPage({
      saved,
      languages: [saved],
      routes: { "GET /api/pronunciation/words": { status: 200, body: soundsPayload } },
      clicks: [{ screen: "pronunciation" }],
    });
    assertBooted(page);
    const texts = page.strings.map((s) => s.text);
    for (const label of expected) assert.ok(texts.includes(label), `${saved}: missing ${label}`);
    for (const raw of ["flojo", "mejorando", "dominado"]) {
      if (saved === "en") assert.ok(!texts.includes(raw), `en must not show Spanish status ${raw}`);
    }
  }
});

test("Profile character selector switches active character and reloads bond, voice, memories and avatar label",
  async () => {
    const page = await bootPage({
      saved: "en",
      languages: ["en"],
      characterSwitch: true,
      clicks: [
        { id: "profile-btn" },
        { select: "character-select", value: "sam" },
        { text: en["character.save"] },
      ],
    });
    assertBooted(page);
    const puts = page.requests.filter((r) => r.method === "PUT" && r.path === "/api/character")
      .map((r) => JSON.parse(r.body));
    assert.deepEqual(puts, [{ character_id: "sam" }]);
    const count = (path) => page.requests.filter((r) => r.method === "GET" && r.path === path).length;
    assert.equal(count("/api/companion"), 5,
      "initial boot (standing + bond), Profile open, and post-switch reload (standing + bond)");
    assert.equal(count("/api/companion/memories"), 3, "initial boot, Profile open, and post-switch reload");
    assert.equal(count("/api/companion/voices"), 3, "initial boot, Profile open, and post-switch reload");
    assert.equal(count("/api/avatar/config"), 2, "initial boot and post-switch reload");

    const textsIn = (id) => page.strings.filter((s) => s.id === id && s.kind === "text").map((s) => s.text);
    const characterTexts = textsIn("companion-character");
    assert.ok(characterTexts.some((t) => t.includes("Friendly practice buddy.") && t.includes(en["character.no_avatar"])));
    assert.ok(characterTexts.includes(en["character.saved"]));
    const bondTexts = textsIn("companion-bond");
    assert.ok(bondTexts.includes("Sam Rivera"));
    assert.ok(bondTexts.includes("Sam tracks your weekly rhythm."));
    assert.ok(bondTexts.includes("Prefers morning drills."));
    assert.deepEqual(
      page.strings.filter((s) => s.id === "companion-canvas" && s.kind === "aria-label").map((s) => s.text),
      ["Sam Rivera"],
    );
  });
