// Child process of page.test.mjs (not a test file): boots web/app.js in the fake browser for one scenario, read as JSON
// from stdin, runs its action and prints one JSON summary of the page on stdout, then exits. The summary is always
// written: whatever fails (the page or this script) goes into its `errors`, and to stderr.
//
// Scenario: { saved, languages, width?, docker?, race?, preparedElsewhere?, routes?, clicks?, save?, talk? }
// - saved: the profile's language (null: automatic); languages: navigator.languages; width: the window's (1024);
// - docker: what the classes screen hears is wrong with Docker (null, the default: nothing);
// - routes: answers that replace the fake server's, e.g. { "GET /static/locales/es.json": { status: 500 } };
// - clicks: after start-up, click each in turn as a user would (the element takes the focus, then the click): { screen }
//   is the menu's item for that screen, { id } an element, { label } the control with that aria-label; { wait: ms }
//   lets that much real time go by (the page's timers run) instead; the summary's `steps` says what each step left on
//   screen;
// - race: the classes screen's race (see raceRoutes); preparedElsewhere: ▲▼ on NestJS's route bring its second class
//   being prepared (started in another tab), and the poll finds it still being prepared;
// - save: after start-up, open Profile, pick `save.language` in the language selector (if given) and save;
// - talk: { recorderFails?, open?, before?, settleBefore?, steps }: with a fake socket, microphone and recorder
//   (fake-media.mjs), start a conversation (or, with `open`, the class whose card's control has that aria-label, from
//   the classes screen), let the server send the events of `before` (a class's `class` event; with `settleBefore`, the
//   page's requests are answered before the session opens), make it the learner's turn and run `steps` on the
//   microphone and the session (see talkThrough); the summary's `talk` says what each "look" step saw.
// The summary's `places` says where the session's boxes are (see places()), and `controls` the page's controls with
// their accessible names and focus rings (see controls()).
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { WEB } from "../own-modules.mjs";
import { FOCUS_RING } from "../../../web/components/classes.js";
import { FakeEvent, installFakeBrowser, settle } from "./fake-browser.mjs";
import { installFakeMedia } from "./fake-media.mjs";

const errors = [];
const warnings = [];
const otherConsole = [];
const reportError = (kind) => (err) => {
  const text = `${kind}: ${err?.stack ?? err}`;
  errors.push(text);
  process.stderr.write(`${text}\n`);
};
process.on("uncaughtException", reportError("uncaught exception"));
process.on("unhandledRejection", reportError("unhandled rejection"));
const line = (args) => args.map(String).join(" ");
console.warn = (...args) => warnings.push(line(args));
for (const name of ["log", "info", "debug", "error"]) {
  console[name] = (...args) => otherConsole.push(`${name}: ${line(args)}`);
}

// A class of the classes screen as the API gives it (app/classes_api.py, class_json), pending unless `fields` say
// otherwise. Its status label, which the server writes in Spanish, is English here.
const routeClass = (fields) => ({ why: "", kind: "new", kind_label: "new", doc_urls: [], services: [], origin: "route",
  status: "pending", status_label: fields.status ?? "pending", prep_step: "", prep_error: "", pending_package: null,
  folder: "", test_count: 0, score: null, eval_status: "", eval_step: "", eval_error: "", ...fields });

// NestJS's course: a route of two pending classes (so "Propose another route" is there).
const NEST_CLASSES = [
  routeClass({ id: 1, position: 1, title: "Protect routes by role", why: "Only an admin deletes.",
    doc_urls: ["https://docs.nestjs.com/guards"] }),
  routeClass({ id: 2, position: 2, title: "Validate incoming data", kind: "review", kind_label: "review" }),
];
const nestCourse = (classes) => ({ id: 1, technology: "nestjs", technology_name: "NestJS", knowledge: "Modules",
  knows_nothing: false, status: "route", questions: [], passed: 0, total: classes.length,
  classes: classes.map((c, index) => ({ ...c, position: index + 1 })) });

// Node.js's course: one class in each state that shows something of its own (ready, failed, asking for a package).
const NODE_COURSE = { id: 2, technology: "node", technology_name: "Node.js", knowledge: "Express", knows_nothing: false,
  status: "route", questions: [], passed: 0, total: 3, classes: [
    routeClass({ id: 3, position: 1, title: "Upload files", status: "ready", folder: "C:/classes/node/upload-files",
      test_count: 4 }),
    routeClass({ id: 4, position: 2, title: "Cache with Redis", status: "failed_prep",
      prep_error: "The tests did not pass." }),
    routeClass({ id: 5, position: 3, title: "Send emails", status: "needs_approval", pending_package: {
      name: "multer", url: "https://www.npmjs.com/package/multer", why: "file uploads", docs: null } }),
  ] };

// The companion's voice for each part of Node.js's ready class (app/classroom_api.py, class_speech): its audio is the
// text "speech <section>/<index>". While `speechGate.hold` is on, an answer waits for the talk step
// { speech: "answer" }.
const speechGate = { hold: false, waiting: [] };

function speechRoutes() {
  const routes = {};
  for (let section = 0; section <= 4; section += 1) {
    for (let index = 0; index <= 4; index += 1) {
      const answer = { status: 200, body: { mime: "audio/wav", text: `Spoken part ${section}/${index}`, visemes: [],
        audio_b64: Buffer.from(`speech ${section}/${index}`).toString("base64") } };
      routes[`GET /api/classes/3/speech?section=${section}&index=${index}`] = () => (!speechGate.hold ? answer
        : new Promise((resolve) => { speechGate.waiting.push(() => resolve(answer)); }));
    }
  }
  return routes;
}

// The classes screen's race: NestJS's second class is being prepared and, on the poll's first turn, it is ready, so the
// screen loads the technologies again. That reload answers late: only once ▼ on Node.js's route, whose answer waits for
// the reload to be asked, has been answered and applied (50 ms later); by then the page holds a newer course and drops
// the reload as stale, as a browser would with a slow answer.
function raceRoutes(ok) {
  const step = { prep_step: "Writing the class" };
  const preparing = { ...NEST_CLASSES[1], ...step, status: "preparing", status_label: "preparing" };
  const ready = { ...NEST_CLASSES[1], ...step, status: "ready", status_label: "ready",
    folder: "C:/classes/nestjs/validate-incoming-data", test_count: 2 };
  const technologies = (second) => ok({ docker: null, technologies: [
    { id: "nestjs", name: "NestJS", docs: ["docs.nestjs.com"], services: [],
      course: nestCourse([NEST_CLASSES[0], second]) },
    { id: "react", name: "React", docs: ["react.dev"], services: [], course: null },
    { id: "node", name: "Node.js", docs: ["nodejs.org"], services: [], course: NODE_COURSE },
  ] });
  const [first, ...rest] = NODE_COURSE.classes;
  const moved = [rest[0], first, ...rest.slice(1)].map((c, index) => ({ ...c, position: index + 1 }));
  let reloadAsked;
  const reloading = new Promise((resolve) => { reloadAsked = resolve; });
  let orderAnswered;
  const ordered = new Promise((resolve) => { orderAnswered = resolve; });
  let calls = 0;
  return {
    "GET /api/technologies": () => {
      calls += 1;
      if (calls === 1) return technologies(preparing);
      reloadAsked();
      return ordered.then(() => new Promise((resolve) => { setTimeout(() => resolve(technologies(ready)), 50); }));
    },
    "GET /api/classes/2": ok({ ...ready, course_id: 1, commands: [] }),
    "PUT /api/courses/2/order": () => reloading.then(() => {
      orderAnswered();
      return ok({ ...NODE_COURSE, classes: moved });
    }),
  };
}

// The learner's app of the ready class: what it was last told to do is what it answers. The environment stops with 204.
// A scenario (JSON, so no functions) can change how the class's app and VS Code answer:
// - appPoll: { hangMs } makes every GET of the app after the first (the panel's own, on opening) wait that long;
//   { failSecond: detail } makes the second one fail with 503 and that detail; { running: true } has the app running
//   from the start (as when the class is opened again with its app still up);
// - slowVscode: ms that "Open in VS Code" takes to answer.
function appRoutes(scenario) {
  const poll = scenario.appPoll ?? {};
  const app = poll.running
    ? { running: true, url: "http://localhost:3100", log: ["Nest application successfully started"] }
    : { running: false, url: null, log: [] };
  let gets = 0;
  const get = () => {
    gets += 1;
    if (gets === 2 && poll.failSecond) return { status: 503, body: { detail: poll.failSecond } };
    const answer = { status: 200, body: app };
    if (gets === 1 || !poll.hangMs) return answer;
    return new Promise((resolve) => { setTimeout(() => resolve(answer), poll.hangMs); });
  };
  const set = (running) => ({ status: 200, body: Object.assign(app, running
    ? { running, url: "http://localhost:3100", log: ["Nest application successfully started"] }
    : { running, url: null }) });
  return {
    "GET /api/classes/3/app": get,
    "POST /api/classes/3/app/start": () => set(true),
    "POST /api/classes/3/app/stop": () => set(false),
    "POST /api/classes/3/environment/stop": { status: 204 },
  };
}

// The fake server: the profile with the scenario's language, the locale files from disk, an empty but valid answer
// for every other request of the start-up and of the way back from a session, three technologies for the classes
// screen (with the scenario's Docker problem) and the voice of the parts of the ready class, which can be opened. No
// answer carries Spanish text.
function evalRoutes(scenario, ok) {
  const sampleEval = (passed, score, id, summary, spoken) => ({
    id,
    score,
    passed,
    checks_passed: passed ? 4 : 3,
    checks_total: 4,
    created_at: "2026-12-11T15:00:00Z",
    review: {
      score,
      score_capped: !passed,
      passed,
      checks: { expected: 4, total: 4, passed: passed ? 4 : 3, failed: passed ? 0 : 1,
        failed_suites: 0, all_passed: passed, error: passed ? null : "1 test(s) failed." },
      summary,
      strengths: ["Proper Pipe checks."],
      improvements: [{ file: "src/upload.controller.ts", lines: "10-16", change: "Extract validator.",
        why: "Cleaner controller.", doc_url: "https://docs.nestjs.com/techniques/file-upload" }],
      technique: { appropriate: true, note: "Uses Multer options well.", better: null },
      next_step: "Add unit tests for corrupted streams.",
      spoken_summary: spoken,
    },
  });
  const baseClass = { ...NODE_COURSE.classes[0], course_id: 2, commands: [], evaluations: [] };
  if (scenario.evalFlow === "already_passed") {
    const ev = sampleEval(true, 4, 15, "Previously passed review.", "Already passed.");
    return {
      "GET /api/classes/3": ok({ ...baseClass, status: "passed", score: 4, evaluations: [ev] }),
      "GET /api/classes/3/solution": ok({ files: [{ path: "src/upload.controller.ts",
        content: "export class UploadController {}" }] }),
    };
  }
  if (scenario.classesReview) {
    const passedEval = sampleEval(true, 4, 21, "Strong passed evaluation.", "Great job!");
    const cappedEval = sampleEval(false, 3, 22, "Needs error filter.", "Almost there.");
    const passedCls = { ...baseClass, status: "passed", score: 4 };
    const scoredReadyCls = routeClass({ id: 6, position: 4, title: "Handle queues", status: "ready",
      folder: "C:/classes/node/queues", test_count: 3, score: 3 });
    const course = { ...NODE_COURSE, passed: 1, total: 4, classes: [passedCls, ...NODE_COURSE.classes.slice(1),
      scoredReadyCls] };
    return {
      "GET /api/technologies": ok({ docker: null, technologies: [
        { id: "nestjs", name: "NestJS", docs: ["docs.nestjs.com"], services: [], course: nestCourse(NEST_CLASSES) },
        { id: "react", name: "React", docs: ["react.dev"], services: [], course: null },
        { id: "node", name: "Node.js", docs: ["nodejs.org"], services: [], course },
      ] }),
      "GET /api/classes/3": ok({ ...passedCls, course_id: 2,
        commands: [{ role: "reviewer", tool: "run", detail: "npx vitest run", exit_code: 0, seconds: 2,
          timed_out: false, refused: false, at: "2026-12-11T15:00:00Z" }],
        evaluations: [passedEval] }),
      "GET /api/classes/3/solution": ok({ files: [{ path: "src/upload.controller.ts",
        content: "export class UploadController {}" }] }),
      "GET /api/classes/6": ok({ ...scoredReadyCls, course_id: 2, commands: [], evaluations: [cappedEval] }),
    };
  }
  const flow = scenario.evalFlow;
  let started = false;
  let gets = 0;
  const passing = flow === "pass";
  const ev = passing
    ? sampleEval(true, 4, 11, "Clean upload handler with size and mime validation.",
      "Great work! All checks passed with 4 out of 5.")
    : sampleEval(false, 3, 12, "Missing 400 validation check.", "Almost there, fix the failing test.");
  return {
    "GET /api/classes/3": () => {
      if (!started) return ok(baseClass);
      gets += 1;
      if (gets === 1) {
        return ok({
          ...baseClass,
          eval_status: "running",
          eval_step: "The instructor reviews your code",
          commands: [{ role: "reviewer", detail: "cat src/upload.controller.ts" }],
        });
      }
      return ok({ ...baseClass, status: passing ? "passed" : "ready", score: ev.score,
        eval_status: "", eval_step: "", evaluations: [ev] });
    },
    "POST /api/classes/3/evaluate": () => {
      started = true;
      gets = 0;
      return { status: 202, body: { ...baseClass, eval_status: "running", eval_step: "Running tests" } };
    },
    [`GET /api/classes/3/evaluations/${ev.id}/speech`]: ok({
      mime: "audio/wav",
      face: passing ? "happy" : "neutral",
      text: ev.review.spoken_summary,
      visemes: [],
      audio_b64: Buffer.from(`verdict ${ev.id}`).toString("base64"),
    }),
    "GET /api/classes/3/solution": () => (started && passing && gets >= 2
      ? ok({ files: [{ path: "src/upload.controller.ts", content: "export class UploadController {}" }] })
      : { status: 403, body: { detail: "Locked" } }),
  };
}

function fakeServer(scenario) {
  const ok = (body) => ({ status: 200, body });
  const routes = {
    "GET /api/profile": ok({ name: "", target_role: "", job_description: "", experience: "", vocabulary: [],
      language: scenario.saved }),
    "PUT /api/profile": ({ body }) => ({ status: 200, text: body }),
    "GET /api/interview-options": ok({ personas: [], types: [] }),
    "GET /api/lessons": ok([]),
    // asked for when a session leaves the screen (with the lessons again and the companion's standing)
    "GET /api/projects": ok([]),
    "GET /api/stories": ok({ stories: [], categories: [] }),
    // asked for when the classes screen is shown: a technology with a route of two pending classes, one without a
    // course and one whose classes are ready, failed and asking for a package, so that the controls of every card
    // and state are checked (a kind's label, which the server writes in Spanish, is English here); Docker answers
    "GET /api/technologies": ok({ docker: scenario.docker ?? null, technologies: [
      { id: "nestjs", name: "NestJS", docs: ["docs.nestjs.com"], services: [], course: nestCourse(NEST_CLASSES) },
      { id: "react", name: "React", docs: ["react.dev"], services: [], course: null },
      { id: "node", name: "Node.js", docs: ["nodejs.org"], services: [], course: NODE_COURSE },
    ] }),
    // ▲▼ on NestJS's route: its two classes, the other way round
    "PUT /api/courses/1/order": ok(nestCourse([...NEST_CLASSES].reverse())),
    // "Prepare" on NestJS's first class: it comes back being prepared (app/prepare_api.py, class_detail)
    "POST /api/classes/1/prepare": { status: 202, body: { ...NEST_CLASSES[0], status: "preparing",
      status_label: "preparing", prep_step: "Setting up the container", course_id: 1, commands: [] } },
    // "Open in VS Code" on Node.js's ready class (on its card or in its panel): nothing to answer
    "POST /api/classes/3/vscode": scenario.slowVscode
      ? () => new Promise((resolve) => { setTimeout(() => resolve({ status: 204 }), scenario.slowVscode); })
      : { status: 204 },
    "POST /api/classes/3/terminal": { status: 204 },
    ...evalRoutes(scenario, ok),
    // The learner's app of that class (app/classroom_api.py): stopped until "Start your app", with its output
    ...appRoutes(scenario),
    ...speechRoutes(),
    "GET /api/avatar/config": ok({ character_id: "maya", model: false, faces: {}, moves: {}, idles: [] }),
    "GET /api/characters": ok({ active: "maya", characters: [
      { id: "maya", name: "Maya Brooks", description: "Supportive peer coach.", has_avatar: false, source: "builtin" },
    ] }),
    "GET /api/companion": ok({ id: "maya", name: "Maya Brooks", avatar: false, bond_hint: null,
      streak: 0, studied_days: 0, days_away: 0, affection: 50, affection_max: 200,
      mood: { id: "friendly", label: "friendly", face: "neutral", tone: "amber" },
      stage: { id: "new_acquaintances", label: "just met", conversations: 0, next_at: 3, by_affection: false,
        base_label: "just met", affection_from: null },
      greeting: null }),
    "GET /api/companion/memories": ok({ memories: [] }),
    "GET /api/companion/voices": ok({ character_id: "maya", candidates: [], sample: "", speed_min: 0.8, speed_max: 1.2,
      current: { voice: "af_heart", speed: 1, pitch: 0, timbre: 0, expressiveness: 1, pauses: 0 },
      knobs: { pitch: { min: -4, max: 4 }, timbre: { min: 0, max: 30 }, expressiveness: { min: 0.5, max: 2 },
        pauses: { min: 0, max: 1 } } }),
    "GET /api/brain": ok({ provider: "agy", providers: [
      { id: "agy", label: "Antigravity (agy)", available: true },
      { id: "claude", label: "Claude", available: true },
    ] }),
    "GET /api/health": ok({ ok: true, stt_device: "cpu", phoneme_device: "off", warnings: [] }),
  };
  for (const name of readdirSync(join(WEB, "locales"))) {
    routes[`GET /static/locales/${name}`] = { status: 200, text: readFileSync(join(WEB, "locales", name), "utf8") };
  }
  if (scenario.race) Object.assign(routes, raceRoutes(ok));
  if (scenario.preparedElsewhere) {
    const preparing = { ...NEST_CLASSES[1], status: "preparing", status_label: "preparing",
      prep_step: "Writing the class" };
    routes["PUT /api/courses/1/order"] = ok(nestCourse([preparing, NEST_CLASSES[0]]));
    routes["GET /api/classes/2"] = ok({ ...preparing, course_id: 1, commands: [] });
  }
  if (scenario.characterSwitch) {
    let active = "maya";
    const characters = [
      { id: "maya", name: "Maya Brooks", description: "Supportive peer coach.", has_avatar: false, source: "builtin" },
      { id: "sam", name: "Sam Rivera", description: "Friendly practice buddy.", has_avatar: false, source: "local" },
    ];
    const standingFor = () => (active === "sam"
      ? { id: "sam", name: "Sam Rivera", avatar: false, bond_hint: "Sam tracks your weekly rhythm.",
        streak: 2, studied_days: 5, days_away: 0, affection: 90, affection_max: 200,
        mood: { id: "enthusiastic", label: "enthusiastic", face: "happy", tone: "coral" },
        stage: { id: "practice_partners", label: "practice partners", conversations: 4, next_at: 10,
          by_affection: false, base_label: "practice partners", affection_from: null },
        greeting: { text: "Ready to practice with Sam?", face: "happy" } }
      : { id: "maya", name: "Maya Brooks", avatar: false, bond_hint: "Maya tracks your streak.",
        streak: 0, studied_days: 0, days_away: 0, affection: 50, affection_max: 200,
        mood: { id: "friendly", label: "friendly", face: "neutral", tone: "amber" },
        stage: { id: "new_acquaintances", label: "just met", conversations: 0, next_at: 3,
          by_affection: false, base_label: "just met", affection_from: null },
        greeting: null });
    const voicesFor = () => (active === "sam"
      ? { character_id: "sam", candidates: [{ id: "am_adam", label: "Adam" }], sample: "Hi, I'm Sam.", speed_min: 0.8, speed_max: 1.2,
        current: { voice: "am_adam", speed: 1, pitch: 0, timbre: 0, expressiveness: 1, pauses: 0 },
        knobs: { pitch: { min: -4, max: 4 }, timbre: { min: 0, max: 30 }, expressiveness: { min: 0.5, max: 2 },
          pauses: { min: 0, max: 1 } } }
      : { character_id: "maya", candidates: [{ id: "af_heart", label: "Heart" }], sample: "Hi, I'm Maya.", speed_min: 0.8, speed_max: 1.2,
        current: { voice: "af_heart", speed: 1, pitch: 0, timbre: 0, expressiveness: 1, pauses: 0 },
        knobs: { pitch: { min: -4, max: 4 }, timbre: { min: 0, max: 30 }, expressiveness: { min: 0.5, max: 2 },
          pauses: { min: 0, max: 1 } } });
    Object.assign(routes, {
      "GET /api/avatar/config": () => ok({ character_id: active, model: false, faces: {}, moves: {}, idles: [] }),
      "GET /api/characters": () => ok({ active, characters }),
      "PUT /api/character": ({ body }) => {
        active = JSON.parse(body).character_id;
        return ok({ active, characters });
      },
      "GET /api/companion": () => ok(standingFor()),
      "GET /api/companion/memories": () => ok({
        memories: active === "sam" ? [{ id: 7, text: "Prefers morning drills.", created_at: "2026-12-20T12:00:00Z" }] : [],
      }),
      "GET /api/companion/voices": () => ok(voicesFor()),
    });
  }
  return Object.assign(routes, scenario.routes);
}

// The items of the header's menu.
const menuItems = (document) => [...document.getElementById("main-nav").children];

// The focused element's name: its aria-label, else its id, else its text (the body: "BODY").
const focusName = (document) => [document.activeElement].map((node) => node.getAttribute("aria-label") || node.id
  || (node === document.body ? "BODY" : node.textContent))[0];

// What the screen shows after a click: the panels shown, the switches marked as the current page (a menu item by its
// screen, the profile button by its id), what was scrolled into view since the click before and where the focus is.
function screenState(document, record, scrolledBefore) {
  const switches = [...menuItems(document), document.getElementById("profile-btn")];
  return {
    shown: [...document.querySelectorAll(".tab-panel")].filter((panel) => !panel.classList.contains("hidden"))
      .map((panel) => panel.id),
    current: switches.filter((node) => node.getAttribute("aria-current") === "page")
      .map((node) => node.id || node.dataset.screen),
    scrolled: record.scrolls.slice(scrolledBefore)
      .map(({ target, options }) => ({ to: target.id || target.dataset.screen, options })),
    focus: focusName(document),
  };
}

// The tags of the page's controls (see controls()).
const CONTROL_TAGS = "button, summary, a, input, select, textarea";

// What a click step points at: an element by its id, a menu item by its screen or a control by its aria-label.
function clickTarget(document, click) {
  if (click.id) return document.getElementById(click.id);
  if (click.label) {
    return [...document.querySelectorAll(CONTROL_TAGS)].find((node) => node.getAttribute("aria-label") === click.label);
  }
  if (click.text) {
    return [...document.querySelectorAll(CONTROL_TAGS)].find((node) => node.textContent.trim() === click.text);
  }
  return menuItems(document).find((item) => item.dataset.screen === click.screen);
}

// Clicks each element of `clicks` as a user would (it takes the focus, then the click) and records what each click
// left on screen.
async function clickThrough(document, record, clicks) {
  const steps = [];
  for (const click of clicks) {
    if (click.wait) {
      const scrolledBefore = record.scrolls.length;
      await new Promise((resolve) => setTimeout(resolve, click.wait));
      if (!(await settle(record))) errors.push(`the wait of ${click.wait} ms did not settle`);
      steps.push(screenState(document, record, scrolledBefore));
      continue;
    }
    if (click.select) {
      const target = document.getElementById(click.select);
      if (!target) {
        errors.push(`nothing to select for ${JSON.stringify(click)}`);
        continue;
      }
      const scrolledBefore = record.scrolls.length;
      target.focus();
      target.value = click.value;
      target.dispatchEvent(new FakeEvent("input", { bubbles: true }));
      target.dispatchEvent(new FakeEvent("change", { bubbles: true }));
      if (!(await settle(record))) errors.push(`the select on ${JSON.stringify(click)} did not settle`);
      steps.push(screenState(document, record, scrolledBefore));
      continue;
    }
    const target = clickTarget(document, click);
    if (!target) {
      errors.push(`nothing to click for ${JSON.stringify(click)}`);
      continue;
    }
    const scrolledBefore = record.scrolls.length;
    target.focus();
    target.click();
    if (!(await settle(record))) errors.push(`the click on ${JSON.stringify(click)} did not settle`);
    steps.push(screenState(document, record, scrolledBefore));
  }
  return steps;
}

// Opens Profile, picks `language` in the selector as a user would (only an option it offers) and saves.
async function saveProfile(document, record, { language }) {
  const $ = (id) => document.getElementById(id);
  $("profile-btn").click();
  const select = $("profile-language");
  if (language !== undefined) {
    if (![...select.options].some((option) => option.value === language)) errors.push(`no option "${language}"`);
    select.value = language;
    select.dispatchEvent(new FakeEvent("input", { bubbles: true }));
    select.dispatchEvent(new FakeEvent("change", { bubbles: true }));
  }
  $("save-profile-btn").click();
  if (!(await settle(record))) errors.push("the save did not settle");
}

// The containers the session's boxes can be in (session/layout.js), and #practice (the chat, for the class panel and
// the immersion note).
const CONTAINERS = ["feedback-column", "help-panel", "summary-view", "feedback-sheet", "practice"];

// Where each of the session's boxes is: its data-place and the container it is in.
function places(document) {
  const container = (node) => {
    for (let parent = node.parentNode; parent; parent = parent.parentNode) {
      if (CONTAINERS.includes(parent.id)) return parent.id;
    }
    return null;
  };
  const ids = ["class-box", "story-box", "lesson-box", "report-box", "feedback-list", "immersion-note"];
  return Object.fromEntries(ids.map((id) => {
    const node = document.getElementById(id);
    return [id, { place: node.dataset.place ?? null, in: container(node) }];
  }));
}

// Shown: neither the hidden attribute nor the hidden class.
const shown = (node) => !node.hidden && !node.classList.contains("hidden");

// What the narrow layout shows: whether the session is on screen (else the start screen is), the header's status, the
// turns' tags under the bubbles, the sheet and which cards it shows (newest first), the page's inline overflow (the
// open sheet locks the page's scroll), the help panel, the summary switch and the view, and where the boxes are.
function layoutState(document) {
  const $ = (id) => document.getElementById(id);
  const help = $("help-panel");
  return {
    practiceShown: shown($("practice")),
    status: $("status").textContent,
    tags: [...$("log").childNodes].filter((node) => node.tagName === "BUTTON")
      .map((node) => ({ text: node.textContent, shown: shown(node), name: node.getAttribute("aria-label") })),
    sheetOpen: !$("feedback-sheet").hidden,
    cards: [...$("feedback-list").children].map(shown),
    pageOverflow: document.documentElement.style.overflow ?? "", // a browser's unset inline style reads ""
    help: { shown: !help.hidden, open: help.childNodes[0].getAttribute("aria-expanded") === "true",
      title: help.childNodes[0].textContent },
    switchShown: !$("view-switch").hidden,
    view: $("practice").dataset.view ?? null,
    pressed: ["view-summary", "view-chat"].filter((id) => $(id).getAttribute("aria-pressed") === "true"),
    places: places(document),
    focus: focusName(document),
  };
}

// What an audio says: the text in its base64 data (the fake server's and the tests' audio are texts), "" for another.
function audioText(src) {
  const data = /^data:[^,]*;base64,(.*)$/.exec(src);
  return data ? Buffer.from(data[1], "base64").toString() : "";
}

// The parts of the class's voice asked for, in order ("<section>/<index>").
const SPEECH = /^\/api\/classes\/3\/speech\?section=(\d+)&index=(\d+)$/;
const speechAsked = (record) => record.requests.map((request) => SPEECH.exec(request.path)).filter(Boolean)
  .map(([, section, index]) => `${section}/${index}`);

// The panel's "Your app" section, or null without one: its state line, its link (address, target, rel), the note under
// the state (why its state could not be asked for, when the panel opened), the button that starts or stops it, the
// output and whether the stop-environment button is there.
function appState(document) {
  const toggle = document.getElementById("class-app-toggle");
  if (!toggle) return null;
  const line = toggle.parentNode.childNodes[0];
  const link = [...line.querySelectorAll("a")][0];
  const output = document.getElementById("class-app-log");
  const showOutput = document.getElementById("class-app-output");
  return { text: line.textContent, toggle: toggle.textContent,
    link: link ? { href: link.href, target: link.target, rel: link.rel } : null,
    note: line.querySelector(".app-note")?.textContent ?? null,
    output: output.textContent,
    envStop: document.getElementById("class-env-stop") !== null,
    // One row: the state, the two buttons and the output's toggle; the output itself opens under the row.
    row: [...toggle.parentNode.children].map((node) => node.id || node.tagName),
    group: toggle.parentNode.getAttribute("aria-label"),
    outputOpen: !output.hidden, outputExpanded: showOutput.getAttribute("aria-expanded") };
}

// How many times the panel asked for the app's state.
const appAsked = (record) => record.requests.filter((r) => r.method === "GET" && r.path === "/api/classes/3/app").length;

// The class panel: whether it has a class, whether it is right above the log, its text, what its Listen button says and
// whether Previous and Next can be pressed; and the session bar's mode and topic.
function classState(document) {
  const $ = (id) => document.getElementById(id);
  const box = $("class-box");
  const siblings = box.parentNode?.childNodes ?? [];
  return {
    filled: box.childNodes.length > 0,
    beforeLog: siblings.indexOf(box) >= 0 && siblings.indexOf(box) < siblings.indexOf($("log")),
    leastHeight: box.style.getPropertyValue("--class-min"), // class-panel.js's least height above the chat
    collapsed: box.dataset.collapsed === "true",
    collapseExpanded: $("class-collapse")?.getAttribute("aria-expanded") ?? null,
    questions: $("practice").dataset.questions ?? null,
    questionsBarShown: shown($("questions-bar")),
    questionsExpanded: $("questions-toggle")?.getAttribute("aria-expanded") ?? null,
    feedback: $("practice").dataset.feedback ?? null,
    feedbackRailShown: shown($("feedback-rail")),
    feedbackExpanded: $("feedback-collapse")?.getAttribute("aria-expanded") ?? null,
    feedbackBodyHidden: $("feedback-body")?.hidden ?? null,
    // From medium up, the panel and the log share the chat column's middle, the part that scrolls; the talk bar and the
    // ask row are outside it, so they never scroll away.
    // A class's log follows the chat (session/chat.js's followChat): the session's mode on #practice, and the log's
    // least height for its newest line (the fake page has no layout: always the least, 128 px).
    practiceMode: $("practice").dataset.mode ?? null,
    logLeast: $("log").style.getPropertyValue("--log-min"),
    inMiddle: Object.fromEntries([["box", box], ["log", $("log")], ["talk", $("talk-hint").parentNode],
      ["ask", $("ask-row")]].map(([name, node]) => [name, $("chat-middle").contains(node)])),
    text: box.textContent,
    // The panel's own status line (red: the reason an action, or the poll of a running app, failed).
    status: [box.querySelector(".error")].map((line) => (line && shown(line) ? line.textContent : null))[0],
    caption: [$("class-caption")].map((node) => (node && shown(node) ? node.textContent : null))[0],
    listen: $("class-listen")?.textContent ?? null,
    evalProgress: [$("class-eval-progress")].map((node) => {
      const bar = node?.querySelector(".eval-progress-bar");
      return node && bar ? { shown: shown(node), value: bar.getAttribute("aria-valuenow"), text: node.textContent } : null;
    })[0],
    solutionToggleShown: [$("class-solution-toggle")].map((node) => Boolean(node && shown(node)))[0],
    prevDisabled: $("class-prev")?.disabled ?? null,
    nextDisabled: $("class-next")?.disabled ?? null,
    app: appState(document),
    focus: document.activeElement?.id ?? null,
    vscodeBusy: $("class-vscode")?.getAttribute("aria-disabled") ?? null,
    mode: $("session-mode").textContent,
    topic: $("session-topic").textContent,
  };
}

// What the session's microphone shows and did: its phase and look, the recorder's state (session/state.js, the page's
// own module), how many recorders were made, the audio of each turn sent and the lines of the chat; what the server got
// besides the turns (the start and the sections) and every audio made, with what it says and whether it is playing; the
// class panel and the parts of the class's voice asked for; and the layout.
function talkState(document, record, media, state) {
  const mic = document.getElementById("talk-btn");
  const status = mic.parentNode.childNodes[0]; // what floats above the button while it records
  return {
    phase: mic.parentNode.dataset.phase,
    red: mic.classList.contains("is-recording"),
    statusShown: !status.hidden,
    instruction: status.hidden ? null : status.childNodes[2].textContent,
    disabled: mic.disabled,
    replayDisabled: document.getElementById("replay-btn").disabled,
    // The "Correct what I said" buttons of the feedback cards.
    correctButtons: document.querySelectorAll(".correct-btn").length,
    recording: state.recording,
    busy: state.busy,
    recorders: media.recorders.length,
    turns: media.turns(),
    log: [...document.getElementById("log").childNodes].map((node) => node.textContent),
    started: media.sent().find((message) => message.type === "start") ?? null,
    asks: media.sent().filter((message) => message.type === "ask"),
    sections: media.sent().filter((message) => message.type === "section").map((message) => message.index),
    audio: media.audios.map((audio) => ({ text: audioText(audio.src), playing: !audio.paused })),
    class: classState(document),
    speechAsked: speechAsked(record),
    appAsked: appAsked(record),
    layout: layoutState(document),
    ask: askState(document),
  };
}

// The typed doubts of a class: whether the row shows, what the box holds, whether it and Ask can be used, and the
// bubbles of the chat with the nodes of the companion's last one (their tags and whether any is a script or HTML).
function askState(document) {
  const $ = (id) => document.getElementById(id);
  const row = $("ask-row");
  const bubbles = [...$("log").childNodes];
  const last = bubbles.at(-1);
  const tags = [];
  const walk = (node) => { tags.push(node.tagName ?? "#text"); node.childNodes?.forEach(walk); };
  last?.childNodes.forEach(walk);
  return {
    shown: !row.hidden && !row.classList.contains("hidden"),
    value: $("ask-input").value,
    maxLength: $("ask-input").maxLength ?? null,
    sendDisabled: $("ask-send").disabled,
    sendName: $("ask-send").textContent,
    inputName: $("ask-input").getAttribute("aria-label"),
    lastTags: tags,
    lastText: last?.textContent ?? null,
  };
}

// Starts a conversation (or opens a class from its card: `talk.open`), lets the server send `talk.before`, makes it the
// learner's turn (the server opens the session and the companion greets) and runs `talk.steps` in order, each at once
// unless it says otherwise:
// - { pointer: "pointerdown" | "pointermove" | "pointerup", x }: that event of one pointer on the microphone;
// - { type: { id, text } }: the text is typed into that box (an `input` event);
// - { key: "keydown" | "keyup", code: "Space" | "Escape" | "Tab" | "Enter", shift? }: that key, on the focused element (the body when
//   nothing has the focus); the next looks' `keyPrevented` says whether the page prevented its default;
// - { mic: "slow" }: the stream is forgotten (as after a lost one) and the next request for the microphone waits for
//   { mic: "grant" }, which answers every one waiting;
// - { recorder: "stops" }: the last recorder stops by itself, as when the microphone is unplugged;
// - { receive: event }: the server sends that event;
// - { clickTag: n }: a click on the n-th tag under the learner's bubbles (0: the first); { click: id }: on an element,
//   or { click: { in: id, tag } }: on the first element with that tag ("BUTTON", "SUMMARY") inside it;
// - { clickText: text }: a click on the button with that text;
// - { focus: { in: id, tag } }: the focus goes to the first element with that tag inside it, or { focus: id } to that
//   element;
// - { speech: "hold" }: from now on the class's voice answers only when asked to, and { speech: "answer" } answers
//   every part asked for meanwhile;
// - { wait: ms }: that much real time goes by (the page's timers, like the app's poll, run);
// - { audio: "ends" }: the last audio that is playing plays to its end;
// - { resize: width }: the window becomes that wide;
// - { look: name, now: true }: the same, at once (what a request still out has left on the page);
// - { look: name }: waits until the page is quiet and records what the microphone shows (talkState) under `name`.
async function talkThrough(document, record, media, talk, resize) {
  const { state } = await import(pathToFileURL(join(WEB, "session", "state.js")).href);
  const $ = (id) => document.getElementById(id);
  // The socket, the recorder and the file reader answer on timers, which settle() does not wait for: a little real
  // time first.
  const quiet = async (what) => {
    await new Promise((resolve) => setTimeout(resolve, 50));
    if (!(await settle(record, 20))) errors.push(`${what} did not settle`);
  };
  if (talk.open) {
    menuItems(document).find((item) => item.dataset.screen === "classes").click();
    await quiet("the classes screen");
    const open = clickTarget(document, { label: talk.open });
    if (open) open.click();
    else errors.push(`no control named ${talk.open} to open the class`);
  } else {
    $("start-btn").click();
  }
  for (let tries = 0; tries < 40 && !media.sent().some((message) => message.type === "start"); tries += 1) {
    await quiet("the start of the session");
  }
  if (!media.sent().some((message) => message.type === "start")) errors.push("the session did not start");
  for (const event of talk.before ?? []) media.receive(event);
  // `settleBefore`: what `before` made the page ask for is answered before the session opens (the server sends the
  // `class` event first, and the panel's own requests may come back before `session` does).
  if (talk.settleBefore) await quiet("the events before the session");
  media.receive({ type: "session", session_id: 1, base_face: "neutral" });
  media.receive({ type: "reply_text", text: "Hi.", face: "neutral" });
  media.receive({ type: "reply_audio", mime: "audio/wav", audio_b64: "", visemes: null });
  const firstIn = (where) => $(where.in).querySelector(where.tag.toLowerCase());
  const looks = [];
  let keyPrevented = null; // the last key step's
  for (const step of talk.steps) {
    if (step.pointer) {
      const event = new FakeEvent(step.pointer, { bubbles: true });
      Object.assign(event, { pointerId: 1, button: 0, clientX: step.x ?? 0 });
      $("talk-btn").dispatchEvent(event);
    } else if (step.key) {
      const event = new FakeEvent(step.key, { bubbles: true });
      Object.assign(event, { code: step.code, key: step.code === "Space" ? " " : step.code, repeat: false,
        shiftKey: step.shift === true });
      document.activeElement.dispatchEvent(event);
      keyPrevented = event.defaultPrevented;
    } else if (step.type) {
      const box = $(step.type.id);
      box.value = step.type.text;
      box.dispatchEvent(new FakeEvent("input", { bubbles: true }));
    } else if (step.mic === "slow") {
      state.stream = null;
      media.slowDownMic();
    } else if (step.mic === "grant") {
      media.grantMic();
    } else if (step.recorder === "stops") {
      media.recorders.at(-1).stopByItself();
    } else if (step.receive) {
      media.receive(step.receive);
    } else if (step.clickTag !== undefined) {
      const tags = [...$("log").childNodes].filter((node) => node.tagName === "BUTTON");
      if (tags[step.clickTag]) tags[step.clickTag].click();
      else errors.push(`no tag ${step.clickTag} to click`);
    } else if (step.clickText) {
      const target = [...document.querySelectorAll("button")].find((node) => node.textContent === step.clickText);
      if (target) target.click();
      else errors.push(`no button with the text ${step.clickText}`);
    } else if (step.click) {
      const target = typeof step.click === "string" ? $(step.click) : firstIn(step.click);
      if (target) target.click();
      else errors.push(`nothing to click for ${JSON.stringify(step.click)}`);
    } else if (step.focus) {
      const target = typeof step.focus === "string" ? $(step.focus) : firstIn(step.focus);
      if (target) target.focus();
      else errors.push(`nothing to focus for ${JSON.stringify(step.focus)}`);
    } else if (step.speech === "hold") {
      speechGate.hold = true;
    } else if (step.speech === "answer") {
      for (const answer of speechGate.waiting.splice(0)) answer();
    } else if (step.audio === "ends") {
      const playing = media.audios.filter((audio) => !audio.paused).at(-1);
      if (playing) playing.finish();
      else errors.push("no audio is playing to end");
    } else if (step.wait) {
      await new Promise((resolve) => setTimeout(resolve, step.wait)); // real time: the page's timers run
    } else if (step.resize) {
      resize(step.resize);
    } else if (step.look) {
      if (!step.now) await quiet(`the look "${step.look}"`); // `now`: without waiting for requests still out
      looks.push({ look: step.look, ...talkState(document, record, media, state), keyPrevented });
    } else {
      errors.push(`unknown talk step ${JSON.stringify(step)}`);
    }
  }
  return looks;
}

// The texts an element carries in its attributes: [attribute, the property that may hold it instead].
const ATTRIBUTE_TEXTS = [["placeholder", "placeholder"], ["title", "title"], ["aria-label", "ariaLabel"]];

// Every text of the page, with where it shows: the text nodes and the placeholder, title and aria-label of each
// element. `id`: the nearest element with an id (itself or an ancestor).
function pageStrings(root) {
  const strings = [];
  const nearestId = (node) => (node.id || (node.parentNode?.nodeType === 1 ? nearestId(node.parentNode) : ""));
  const visit = (node) => {
    for (const child of node.childNodes) {
      if (child.nodeType === 3) {
        strings.push({ id: nearestId(node), kind: "text", text: child.data });
        continue;
      }
      for (const [kind, property] of ATTRIBUTE_TEXTS) {
        const text = child.getAttribute(kind) ?? child[property];
        if (typeof text === "string") strings.push({ id: nearestId(child), kind, text });
      }
      visit(child);
    }
  };
  visit(root);
  return strings;
}

// The page's controls (buttons, summaries, links and form fields), each with its accessible name as far as the fake
// can tell (its aria-label; else a button's, a summary's or a link's text, a field's label: the one pointing at its id
// or the one around it) and whether it carries the components' focus ring (FOCUS_RING, web/components/classes.js); a
// disabled one says so. A link also gives where it is (the id of its nearest ancestor with one), its address, its
// target and its rel.
function controls(document) {
  const labels = [...document.querySelectorAll("label")];
  const labelOf = (node) => {
    const pointing = labels.find((label) => node.id && label.htmlFor === node.id);
    if (pointing) return pointing.textContent;
    for (let parent = node.parentNode; parent?.nodeType === 1; parent = parent.parentNode) {
      if (parent.tagName === "LABEL") return parent.textContent;
    }
    return "";
  };
  const ring = FOCUS_RING.split(" ");
  const nearestId = (node) => {
    for (let parent = node.parentNode; parent?.nodeType === 1; parent = parent.parentNode) {
      if (parent.id) return parent.id;
    }
    return null;
  };
  return [...document.querySelectorAll(CONTROL_TAGS)].map((node) => {
    const field = !["BUTTON", "SUMMARY", "A"].includes(node.tagName);
    const name = node.getAttribute("aria-label") || (field ? labelOf(node) : node.textContent);
    const control = { tag: node.tagName, id: node.id || null, name: name.trim(),
      ring: ring.every((each) => node.classList.contains(each)), ...(node.disabled ? { disabled: true } : {}) };
    if (node.tagName !== "A") return control;
    return { ...control, in: nearestId(node), href: node.href ?? null, target: node.target ?? null,
      rel: node.rel ?? null };
  });
}

// What the summary says about the page itself.
function describePage(document) {
  const all = (selector) => [...document.querySelectorAll(selector)];
  const elements = (node) => node.childNodes.filter((child) => child.nodeType === 1)
    .flatMap((child) => [child, ...elements(child)]);
  const profile = document.getElementById("profile-btn");
  return {
    lang: document.documentElement.lang,
    menu: menuItems(document).map((item) => ({ screen: item.dataset.screen, text: item.textContent,
      current: item.getAttribute("aria-current") })),
    profile: profile && { name: profile.getAttribute("aria-label"), current: profile.getAttribute("aria-current") },
    panels: all(".tab-panel").map((panel) => ({ id: panel.id, hidden: panel.classList.contains("hidden") })),
    ids: elements(document.body).map((node) => node.id).filter(Boolean),
    strings: pageStrings(document.body),
    places: places(document),
    controls: controls(document),
  };
}

let browser = null;
let steps = [];
let talk = [];
try {
  let input = "";
  for await (const chunk of process.stdin) input += chunk;
  const scenario = JSON.parse(input);
  browser = installFakeBrowser({ webDir: WEB, languages: scenario.languages, routes: fakeServer(scenario),
    width: scenario.width });
  const media = scenario.talk ? installFakeMedia({ recorderFails: scenario.talk.recorderFails }) : null;
  try {
    await import(pathToFileURL(join(WEB, "app.js")).href);
  } catch (err) {
    reportError("import")(err);
  }
  if (!(await settle(browser.record))) errors.push("the start-up did not settle");
  if (scenario.clicks) steps = await clickThrough(browser.document, browser.record, scenario.clicks);
  if (scenario.save) await saveProfile(browser.document, browser.record, scenario.save);
  if (scenario.talk) {
    talk = await talkThrough(browser.document, browser.record, media, scenario.talk, browser.resize);
  }
} catch (err) {
  reportError("scenario")(err);
}

let page = {};
try {
  if (browser) page = describePage(browser.document);
} catch (err) {
  reportError("summary")(err);
}
const record = browser?.record ?? { requests: [], unrouted: [], reloads: 0 };
const summary = { ...page, steps, talk, requests: record.requests, unrouted: record.unrouted, reloads: record.reloads, errors,
  warnings, console: otherConsole };
// Exits once the summary is out: a timer the page left running (e.g. a setInterval) never keeps this process alive.
process.stdout.write(JSON.stringify(summary), () => process.exit(0));
