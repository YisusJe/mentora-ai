import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createTranslator } from "../../web/i18n.js";
import {
  canPrepare, canRemove, COMMAND_DETAIL_MAX, commandLine, POLL_MS, prepareLabel, preparingClass, statusLine,
} from "../../web/screens/prep.js";

// A fake translator that gives back the key and its parameters, so each test sees which text and which values.
const t = (key, params = {}) => `${key} ${JSON.stringify(params)}`;
const locale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const tEn = createTranslator("en", locale("en"));
const tEs = createTranslator("es", locale("es"), locale("en"));

const PACKAGE = { name: "multer", url: "https://www.npmjs.com/package/multer", why: "file uploads", docs: null };
const klass = (status, fields = {}) => ({ id: 7, title: "Upload files", status, prep_step: "", prep_error: "",
  pending_package: null, folder: "", test_count: 0, ...fields });

test("the poll's period and the command's cap", () => {
  assert.equal(POLL_MS, 3000);
  assert.equal(COMMAND_DETAIL_MAX, 120);
});

test("statusLine for each status", () => {
  assert.equal(statusLine(klass("preparing", { prep_step: "Writing the class" }), t),
    `classes.status_preparing ${JSON.stringify({ step: "Writing the class" })}`);
  assert.equal(statusLine(klass("ready", { folder: "C:/clases/upload-files" }), t),
    `classes.status_ready ${JSON.stringify({ folder: "C:/clases/upload-files" })}`);
  assert.equal(statusLine(klass("failed_prep", { prep_error: "The tests did not pass." }), t),
    `classes.status_failed ${JSON.stringify({ error: "The tests did not pass." })}`);
  assert.equal(statusLine(klass("needs_approval", { pending_package: PACKAGE }), t),
    `classes.status_needs_package ${JSON.stringify({ name: "multer" })}`);
  assert.equal(statusLine(klass("pending"), t), "");
  assert.equal(statusLine(klass("passed", { folder: "C:/clases/done" }), t),
    `classes.status_passed ${JSON.stringify({ folder: "C:/clases/done" })}`);
  assert.equal(statusLine(klass("ready", { folder: "C:/clases/a", eval_status: "running",
    eval_step: "Running tests" }), t),
    `classes.status_evaluating ${JSON.stringify({ step: "Running tests" })}`);
  assert.equal(statusLine(klass("ready", { folder: "C:/clases/a", eval_status: "failed",
    eval_error: "Docker down" }), t),
    `classes.status_eval_failed ${JSON.stringify({ error: "Docker down" })}`);
});

test("statusLine with the real texts", () => {
  assert.equal(statusLine(klass("ready", { folder: "C:/clases/a" }), tEn), "Ready · C:/clases/a");
  assert.equal(statusLine(klass("needs_approval", { pending_package: PACKAGE }), tEs), "Pide un paquete: multer");
});

test("canPrepare needs a preparable class, nothing preparing in the app and Docker", () => {
  const free = { anyPreparing: false, dockerProblem: null };
  assert.equal(canPrepare(klass("pending"), free), true);
  assert.equal(canPrepare(klass("failed_prep"), free), true);
  for (const status of ["preparing", "needs_approval", "ready", "passed"]) {
    assert.equal(canPrepare(klass(status), free), false, status);
  }
  assert.equal(canPrepare(klass("pending"), { anyPreparing: true, dockerProblem: null }), false);
  assert.equal(canPrepare(klass("failed_prep"), { anyPreparing: false, dockerProblem: "Docker is not running." }),
    false);
});

test("prepareLabel says again after a failed preparation", () => {
  assert.equal(prepareLabel(klass("pending"), t), "classes.prepare {}");
  assert.equal(prepareLabel(klass("failed_prep"), t), "classes.prepare_again {}");
  assert.equal(prepareLabel(klass("failed_prep"), tEn), "Prepare again");
});

test("preparingClass looks in every course", () => {
  const preparing = klass("preparing", { id: 9 });
  const technologies = [
    { id: "nestjs", course: { classes: [klass("pending", { id: 1 }), klass("ready", { id: 2 })] } },
    { id: "react", course: null },
    { id: "node", course: { classes: [klass("failed_prep", { id: 8 }), preparing] } },
  ];
  assert.equal(preparingClass(technologies), preparing);
  assert.equal(preparingClass(technologies.slice(0, 2)), null);
  assert.equal(preparingClass([{ id: "react", course: null }]), null);
  assert.equal(preparingClass([]), null);
});

test("canRemove follows the removable statuses", () => {
  for (const status of ["pending", "failed_prep", "needs_approval"]) assert.equal(canRemove(klass(status)), true, status);
  for (const status of ["preparing", "ready", "passed"]) assert.equal(canRemove(klass(status)), false, status);
});

test("commandLine marks success, failure, timeout and refusal, caps the detail and rounds the seconds", () => {
  const entry = (fields) => ({ role: "app", tool: "bash", detail: "npm test", exit_code: 0, seconds: 12.4,
    timed_out: false, refused: false, at: "", ...fields });
  const line = (mark, detail, seconds) => `classes.command_line ${JSON.stringify({ mark: `${mark} {}`, detail,
    seconds })}`;
  assert.equal(commandLine(entry({}), t), line("classes.command_ok", "npm test", 12));
  assert.equal(commandLine(entry({ exit_code: 1, seconds: 3.5 }), t), line("classes.command_failed", "npm test", 4));
  assert.equal(commandLine(entry({ exit_code: null }), t), line("classes.command_failed", "npm test", 12));
  // a refusal wins over a clean exit code, and a timeout over a failed one
  assert.equal(commandLine(entry({ refused: true, exit_code: 0 }), t), line("classes.command_refused", "npm test", 12));
  assert.equal(commandLine(entry({ refused: true, timed_out: true }), t),
    line("classes.command_refused", "npm test", 12));
  assert.equal(commandLine(entry({ timed_out: true, exit_code: 137 }), t),
    line("classes.command_timeout", "npm test", 12));
  // a long detail is cut to COMMAND_DETAIL_MAX characters, the last one "…"
  const capped = JSON.parse(commandLine(entry({ detail: "x".repeat(200) }), t).replace(/^\S+ /, "")).detail;
  assert.equal(capped.length, COMMAND_DETAIL_MAX);
  assert.equal(capped, `${"x".repeat(COMMAND_DETAIL_MAX - 1)}…`);
  const exact = "y".repeat(COMMAND_DETAIL_MAX);
  assert.equal(JSON.parse(commandLine(entry({ detail: exact }), t).replace(/^\S+ /, "")).detail, exact);
});

test("commandLine with the real texts", () => {
  const entry = { detail: "npm test", exit_code: 0, seconds: 12.4, timed_out: false, refused: false };
  assert.equal(commandLine(entry, tEn), "✓ npm test · 12 s");
  assert.equal(commandLine({ ...entry, timed_out: true, exit_code: null, seconds: 300 }, tEn),
    "⏱ (cut off) npm test · 300 s");
  assert.equal(commandLine({ ...entry, refused: true }, tEs), "✗ (rechazado) npm test · 12 s");
});
