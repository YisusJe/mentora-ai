// The AI engine selector card (web/companion/brain.js) in the fake browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { installFakeBrowser, settle } from "./support/fake-browser.mjs";
import { card } from "../../web/components/card.js";
import { createTranslator, setTranslator } from "../../web/i18n.js";
import { initBrainPicker } from "../../web/companion/brain.js";

const en = JSON.parse(readFileSync(join(WEB, "locales", "en.json"), "utf8"));
const es = JSON.parse(readFileSync(join(WEB, "locales", "es.json"), "utf8"));

function setupBrowser(routes, locale = "en", messages = en) {
  const { document, record } = installFakeBrowser({ webDir: WEB, languages: [locale], routes });
  setTranslator(createTranslator(locale, messages, en));
  const container = card({ id: "brain-provider" });
  document.body.append(container);
  const picker = initBrainPicker(container);
  return { container, picker, record };
}

test("initBrainPicker renders card controls disabled before load and populates on load()", async () => {
  const { container, picker } = setupBrowser({
    "GET /api/brain": {
      status: 200,
      body: {
        provider: "agy",
        providers: [
          { id: "agy", label: "Antigravity (agy)", available: true },
          { id: "claude", label: "Claude", available: false },
        ],
      },
    },
  });

  const select = container.querySelector("select");
  const button = container.querySelector("button");
  assert.ok(select && button);
  assert.equal(select.disabled, true);
  assert.equal(button.disabled, true);
  assert.equal(container.querySelector("h3").textContent, en["brain.title"]);

  await picker.load();

  assert.equal(select.disabled, false);
  assert.equal(button.disabled, false);
  assert.equal(select.value, "agy");
  assert.deepEqual([...select.options].map((o) => ({ value: o.value, label: o.textContent, disabled: o.disabled })), [
    { value: "agy", label: "Antigravity (agy)", disabled: false },
    { value: "claude", label: "Claude", disabled: true },
  ]);
  const notes = [...container.querySelectorAll("p")];
  assert.ok(notes.some((p) => p.textContent === "Antigravity (agy): available · Claude: not available"));
  assert.ok(notes.some((p) => p.textContent === en["brain.hint"]));
});

test("initBrainPicker renders three providers including OpenAI-compatible (available and unavailable)", async () => {
  const { container, picker } = setupBrowser({
    "GET /api/brain": {
      status: 200,
      body: {
        provider: "openai",
        providers: [
          { id: "agy", label: "Antigravity (agy)", available: false },
          { id: "claude", label: "Claude Code", available: false },
          { id: "openai", label: "OpenAI-compatible", available: true },
        ],
      },
    },
  });

  await picker.load();
  const select = container.querySelector("select");
  assert.equal(select.value, "openai");
  assert.deepEqual([...select.options].map((o) => ({ value: o.value, label: o.textContent, disabled: o.disabled })), [
    { value: "agy", label: "Antigravity (agy)", disabled: true },
    { value: "claude", label: "Claude Code", disabled: true },
    { value: "openai", label: "OpenAI-compatible", disabled: false },
  ]);
  const notes = [...container.querySelectorAll("p")];
  assert.ok(notes.some((p) => p.textContent === "Antigravity (agy): not available · Claude Code: not available · OpenAI-compatible: available"));

  const unconfigured = setupBrowser({
    "GET /api/brain": {
      status: 200,
      body: {
        provider: "claude",
        providers: [
          { id: "agy", label: "Antigravity (agy)", available: false },
          { id: "claude", label: "Claude Code", available: true },
          { id: "openai", label: "OpenAI-compatible", available: false },
        ],
      },
    },
  });
  await unconfigured.picker.load();
  const unavailNotes = [...unconfigured.container.querySelectorAll("p")];
  assert.ok(unavailNotes.some((p) => p.textContent === "Antigravity (agy): not available · Claude Code: available · OpenAI-compatible: not available"));
});

test("initBrainPicker locks controls while saving via PUT /api/brain and updates status", async () => {
  let resolvePut;
  const { container, picker, record } = setupBrowser({
    "GET /api/brain": {
      status: 200,
      body: {
        provider: "agy",
        providers: [
          { id: "agy", label: "Antigravity (agy)", available: true },
          { id: "claude", label: "Claude", available: true },
        ],
      },
    },
    "PUT /api/brain": ({ body }) => new Promise((resolve) => {
      resolvePut = () => resolve({
        status: 200,
        body: {
          provider: JSON.parse(body).provider,
          providers: [
            { id: "agy", label: "Antigravity (agy)", available: true },
            { id: "claude", label: "Claude", available: true },
          ],
        },
      });
    }),
  }, "es", es);

  await picker.load();
  const select = container.querySelector("select");
  const button = container.querySelector("button");
  const status = [...container.querySelectorAll("p")].at(-1);

  select.value = "claude";
  button.click();
  assert.equal(select.disabled, true);
  assert.equal(button.disabled, true);
  assert.equal(status.textContent, es["brain.saving"]);

  resolvePut();
  await settle(record);

  const puts = record.requests.filter((r) => r.method === "PUT" && r.path === "/api/brain");
  assert.equal(puts.length, 1);
  assert.deepEqual(JSON.parse(puts[0].body), { provider: "claude" });
  assert.equal(select.disabled, false);
  assert.equal(button.disabled, false);
  assert.equal(status.textContent, es["brain.saved"]);
  assert.equal(status.className, "ok");
});

test("initBrainPicker shows load error and keeps controls disabled", async () => {
  const { container, picker } = setupBrowser({
    "GET /api/brain": { status: 500, body: { detail: "boom" } },
  });

  await picker.load();

  assert.equal(container.querySelector("select").disabled, true);
  assert.equal(container.querySelector("button").disabled, true);
  const status = [...container.querySelectorAll("p")].at(-1);
  assert.equal(status.textContent, en["brain.load_failed"].replace("{message}", "boom"));
  assert.equal(status.className, "error");
});

test("initBrainPicker distinguishes server error detail and network failure on save", async () => {
  let failNetwork = false;
  const { container, picker, record } = setupBrowser({
    "GET /api/brain": {
      status: 200,
      body: {
        provider: "agy",
        providers: [
          { id: "agy", label: "Antigravity (agy)", available: true },
          { id: "claude", label: "Claude", available: true },
        ],
      },
    },
    "PUT /api/brain": () => {
      if (failNetwork) throw new TypeError("fetch failed");
      return { status: 503, body: { detail: "Motor no disponible." } };
    },
  });

  await picker.load();
  const button = container.querySelector("button");
  const status = [...container.querySelectorAll("p")].at(-1);

  button.click();
  await settle(record);
  assert.equal(status.textContent, en["brain.save_failed"].replace("{message}", "Motor no disponible."));
  assert.equal(status.className, "error");

  failNetwork = true;
  button.click();
  await settle(record);
  assert.equal(status.textContent, en["brain.save_server_down"]);
  assert.equal(status.className, "error");
});
