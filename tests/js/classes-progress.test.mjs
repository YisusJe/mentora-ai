import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { WEB } from "./own-modules.mjs";
import { installFakeBrowser } from "./support/fake-browser.mjs";
import { createTranslator } from "../../web/i18n.js";
import {
  COURSE_STAGE_KEYS,
  PREP_STAGE_KEYS,
  activityLines,
  courseProgressState,
  createLiveProgress,
  formatElapsed,
  prepProgressState,
} from "../../web/classes-progress.js";

installFakeBrowser({ webDir: WEB, languages: ["en"], routes: {} });
const readLocale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const tEn = createTranslator("en", readLocale("en"));
const tEs = createTranslator("es", readLocale("es"), readLocale("en"));

test("formatElapsed formats seconds and minutes cleanly", () => {
  assert.equal(formatElapsed(0), "0s");
  assert.equal(formatElapsed(42.4), "42s");
  assert.equal(formatElapsed(75), "1m 15s");
});

test("courseProgressState maps stages, percent and doc counts", () => {
  assert.deepEqual(
    courseProgressState("route", { stage: "docs", docs_read: 3 }),
    {
      stepKey: "classes.course_step_route",
      stageIndex: 1,
      percent: 42,
      hintKey: "classes.course_hint_docs_count",
      hintParams: { count: 3 },
    },
  );
  assert.equal(courseProgressState("route", { stage: "writing" }).stageIndex, 2);
  assert.equal(courseProgressState("route", { stage: "saving" }).percent, 95);
  assert.equal(courseProgressState("questions", { stage: "writing" }).stageIndex, 1);
  assert.equal(courseProgressState("questions", { stage: "saving" }).stageIndex, 2);
  assert.equal(courseProgressState("constructor", { stage: "init" }).stepKey, "classes.course_step_route");
  assert.equal(courseProgressState("__proto__", { stage: "init" }).stepKey, "classes.course_step_route");
});

test("prepProgressState maps each preparation step to stage and percent", () => {
  assert.equal(prepProgressState("Preparando el contenedor y los servicios", null).stageIndex, 0);
  const writing = prepProgressState("El instructor lee la documentacion y escribe la clase", { docs_read: 4 });
  assert.equal(writing.stageIndex, 1);
  assert.equal(writing.hintKey, "classes.prep_hint_write_docs");
  assert.equal(prepProgressState("La app comprueba el entorno: npm ci y tests", null).stageIndex, 2);
  assert.equal(prepProgressState("El instructor arregla lo que fallo", null).stageIndex, 3);
  assert.equal(prepProgressState("Entregando la clase y copiando los tipos", null).stageIndex, 4);
});

test("prepProgressState matches neutral activity.stage codes regardless of stepText language", () => {
  assert.deepEqual(
    prepProgressState("Préparation du conteneur et des services", { stage: "setup" }),
    { stageIndex: 0, percent: 15, hintKey: "classes.prep_hint_env", hintParams: {} },
  );
  assert.deepEqual(
    prepProgressState("O instrutor escreve a aula", { stage: "writing", docs_read: 4 }),
    { stageIndex: 1, percent: 43, hintKey: "classes.prep_hint_write_docs", hintParams: { count: 4 } },
  );
  assert.deepEqual(
    prepProgressState("Vérification de l'environnement", { stage: "checking" }),
    { stageIndex: 2, percent: 68, hintKey: "classes.prep_hint_check", hintParams: {} },
  );
  assert.deepEqual(
    prepProgressState("Correção do que falhou", { stage: "fixing" }),
    { stageIndex: 3, percent: 82, hintKey: "classes.prep_hint_fix", hintParams: {} },
  );
  assert.deepEqual(
    prepProgressState("Livraison du cours", { stage: "delivering" }),
    { stageIndex: 4, percent: 95, hintKey: "classes.prep_hint_deliver", hintParams: {} },
  );
});

test("activityLines prefers live activity lines and falls back to command lines", () => {
  assert.deepEqual(
    activityLines({ lines: ["✓ read_doc https://docs.aws.amazon.com/s3"] }, [{ detail: "ignored" }], tEn),
    ["✓ read_doc https://docs.aws.amazon.com/s3"],
  );
  const fallback = activityLines(
    null,
    [{ role: "app", tool: "run", detail: "npx vitest run", exit_code: 0, seconds: 2.1, timed_out: false, refused: false }],
    tEn,
  );
  assert.deepEqual(fallback, ["✓ npx vitest run · 2 s"]);
  assert.deepEqual(activityLines(null, [], tEn), []);
});

test("createLiveProgress updates bar, stages, elapsed time and collapsible terminal", () => {
  const toggles = [];
  const widget = createLiveProgress({
    translate: tEn,
    ariaLabel: tEn("classes.course_progress_label"),
    stageKeys: COURSE_STAGE_KEYS.route,
    initialOpen: true,
    onToggle: (open) => toggles.push(open),
  });

  widget.update({
    stepText: tEn("classes.course_step_route"),
    percent: 42,
    stageIndex: 1,
    hintText: tEn("classes.course_hint_docs_count", { count: 3 }),
    elapsedSeconds: 18,
    lines: ["[agente] Starting", "✓ read_doc https://docs.aws.amazon.com/s3 (0.4 s)"],
  });

  const bar = widget.node.querySelector(".live-progress-bar");
  assert.equal(bar.getAttribute("role"), "progressbar");
  assert.equal(bar.getAttribute("aria-valuenow"), "42");
  assert.ok(widget.node.textContent.includes("42%"));
  assert.ok(widget.node.textContent.includes("18s"));
  assert.ok(widget.node.textContent.includes("✓ Setup"));
  assert.ok(widget.node.textContent.includes("2 lines"));
  assert.ok(widget.node.textContent.includes("✓ read_doc https://docs.aws.amazon.com/s3 (0.4 s)"));

  const btn = widget.node.querySelector("button");
  assert.equal(btn.getAttribute("aria-expanded"), "true");
  btn.click();
  assert.equal(btn.getAttribute("aria-expanded"), "false");
  assert.deepEqual(toggles, [false]);
  assert.equal(PREP_STAGE_KEYS.length, 5);
  assert.ok(tEs("classes.live_terminal").length > 0);
});
