// Regression tests for voice picker stale-save guard, bond/voice error cleanup, and WebGL probe caching.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { installFakeBrowser, settle } from "./support/fake-browser.mjs";
import { card } from "../../web/components/card.js";
import { createTranslator, setTranslator } from "../../web/i18n.js";
import { initVoicePicker } from "../../web/companion/voice.js";
import { initBondPanel } from "../../web/companion/bond.js";
import { initCompanion } from "../../web/companion/companion.js";

const en = JSON.parse(readFileSync(join(WEB, "locales", "en.json"), "utf8"));

const MAYA_VOICES = {
  character_id: "maya",
  candidates: [{ id: "af_heart", label: "Heart" }],
  sample: "Hi, I'm Maya.",
  speed_min: 0.8,
  speed_max: 1.2,
  current: { voice: "af_heart", speed: 1, pitch: 0, timbre: 0, expressiveness: 1, pauses: 0 },
  knobs: {
    pitch: { min: -4, max: 4 },
    timbre: { min: 0, max: 30 },
    expressiveness: { min: 0.5, max: 2 },
    pauses: { min: 0, max: 1 },
  },
};

const MAYA_STANDING = {
  id: "maya",
  name: "Maya Brooks",
  avatar: false,
  bond_hint: "Maya tracks your streak.",
  streak: 2,
  studied_days: 5,
  days_away: 0,
  affection: 80,
  affection_max: 200,
  mood: { id: "friendly", label: "friendly", face: "neutral", tone: "amber" },
  stage: {
    id: "new_acquaintances",
    label: "just met",
    conversations: 1,
    next_at: 3,
    by_affection: false,
    base_label: "just met",
    affection_from: null,
  },
  greeting: null,
};

test("initVoicePicker sends character_id on PUT (not preview) and clears controls on load failure", async () => {
  let failLoad = false;
  const played = [];
  const { document, record } = installFakeBrowser({
    webDir: WEB,
    languages: ["en"],
    routes: {
      "GET /api/companion/voices": () => (failLoad
        ? { status: 500, body: { detail: "boom" } }
        : { status: 200, body: MAYA_VOICES }),
      "PUT /api/companion/voice": { status: 200, body: MAYA_VOICES.current },
    },
  });
  setTranslator(createTranslator("en", en, en));
  const container = card({ id: "companion-voice" });
  document.body.append(container);
  const voicePicker = initVoicePicker(container, async (url) => {
    played.push(url);
    return null;
  });

  await voicePicker.load();
  const picker = container.querySelector("#companion-voice-select");
  const buttons = container.querySelectorAll("button");
  const listenBtn = buttons[0];
  const saveBtn = buttons[1];
  assert.equal(picker.options.length, 1);
  assert.equal(picker.value, "af_heart");

  listenBtn.click();
  await settle(record);
  assert.equal(played.length, 1);
  assert.equal(new URLSearchParams(played[0].split("?")[1]).has("character_id"), false);

  saveBtn.click();
  await settle(record);
  const putCall = record.requests.find((call) => call.method === "PUT" && call.path === "/api/companion/voice");
  assert.ok(putCall);
  assert.equal(JSON.parse(putCall.body).character_id, "maya");

  failLoad = true;
  await voicePicker.load();
  assert.equal(picker.options.length, 0);
  assert.equal(listenBtn.disabled, true);
  assert.equal(saveBtn.disabled, true);
  const rangeInputs = [...container.querySelectorAll("input")].filter((node) => node.type === "range");
  assert.equal(rangeInputs.length, 5);
  for (const input of rangeInputs) {
    assert.equal(input.getAttribute("aria-valuetext"), null);
  }
});

test("initBondPanel resets stale standing and memories when reload fails", async () => {
  let failLoad = false;
  const { document } = installFakeBrowser({
    webDir: WEB,
    languages: ["en"],
    routes: {
      "GET /api/companion": () => (failLoad
        ? { status: 500, body: { detail: "boom" } }
        : { status: 200, body: MAYA_STANDING }),
      "GET /api/companion/memories": () => (failLoad
        ? { status: 500, body: { detail: "boom" } }
        : { status: 200, body: { memories: [{ id: 1, text: "Likes morning runs.", created_at: "2026-12-20T12:00:00Z" }] } }),
    },
  });
  setTranslator(createTranslator("en", en, en));
  const container = card({ id: "companion-bond" });
  document.body.append(container);
  const bondPanel = initBondPanel(container);

  await bondPanel.load();
  assert.equal(container.querySelector("h3").textContent, "Maya Brooks");
  const meter = container.querySelector(".affection");
  assert.ok(meter && !meter.classList.contains("hidden"));
  assert.ok(container.textContent.includes("Likes morning runs."));

  failLoad = true;
  await bondPanel.load();
  assert.equal(container.querySelector("h3").textContent, en["bond.title"]);
  assert.equal(meter.classList.contains("hidden"), true);
  assert.equal(container.textContent.includes("Likes morning runs."), false);
});

test("initCompanion caches WebGL probe and releases the probe context once", async () => {
  const { document } = installFakeBrowser({
    webDir: WEB,
    languages: ["en"],
    routes: {
      "GET /api/avatar/config": { status: 200, body: { character_id: "maya", model: true, faces: {}, moves: {}, idles: [] } },
    },
  });
  setTranslator(createTranslator("en", en, en));

  const pane = document.createElement("aside");
  pane.id = "companion-pane";
  pane.classList.add("hidden");
  document.body.append(pane);

  let getContextCalls = 0;
  let loseContextCalls = 0;
  const origCreateElement = document.createElement.bind(document);
  document.createElement = (tag) => {
    const node = origCreateElement(tag);
    if (tag === "canvas") {
      node.getContext = () => {
        getContextCalls += 1;
        return {
          getExtension: (name) => (name === "WEBGL_lose_context"
            ? { loseContext: () => { loseContextCalls += 1; } }
            : null),
        };
      };
    }
    return node;
  };

  for (let i = 0; i < 5; i += 1) {
    await initCompanion();
  }
  assert.equal(getContextCalls, 1);
  assert.equal(loseContextCalls, 1);
});
