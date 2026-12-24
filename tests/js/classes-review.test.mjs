import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { WEB } from "./own-modules.mjs";
import { installFakeBrowser } from "./support/fake-browser.mjs";
import { createTranslator } from "../../web/i18n.js";
import {
  createEvalProgress,
  evalProgressPercent,
  evalProgressStage,
  evaluatingClass,
  formatChecks,
  formatScore,
  isSafeDocUrl,
  latestReviewerCommand,
  renderEvaluation,
  renderSolutionBox,
} from "../../web/classes-review.js";

installFakeBrowser({ webDir: WEB, languages: ["en"], routes: {} });
const readLocale = (code) => JSON.parse(readFileSync(new URL(`../../web/locales/${code}.json`, import.meta.url), "utf8"));
const tEn = createTranslator("en", readLocale("en"));
const tEs = createTranslator("es", readLocale("es"), readLocale("en"));

test("formatScore, formatChecks, isSafeDocUrl and evaluatingClass", () => {
  assert.equal(formatScore(4, tEn), "4/5");
  assert.equal(formatChecks({ passed: 5, total: 5, error: null }, tEn), "5/5 tests passed");
  assert.equal(formatChecks({ passed: 2, total: 5, error: "1 failed" }, tEs), "2 de 5 tests pasan (1 failed)");
  assert.equal(isSafeDocUrl("https://docs.nestjs.com/guards"), true);
  assert.equal(isSafeDocUrl("http://docs.nestjs.com/guards"), false);
  assert.equal(isSafeDocUrl("javascript:alert(1)"), false);

  const running = { id: 9, eval_status: "running" };
  assert.equal(evaluatingClass([{ course: { classes: [{ id: 1, eval_status: "" }, running] } }]), running);
  assert.equal(evaluatingClass([{ course: { classes: [{ id: 1, eval_status: "failed" }] } }]), null);
});

test("renderEvaluation shows capped notice, safe links only, and better technique when flagged", () => {
  const ev = {
    id: 1,
    score: 3,
    passed: false,
    checks_passed: 3,
    checks_total: 5,
    review: {
      score: 3,
      score_capped: true,
      passed: false,
      checks: { expected: 5, total: 5, passed: 3, failed: 2, failed_suites: 0, all_passed: false, error: "2 test(s) failed." },
      summary: "Logic works partially but validation fails.",
      strengths: ["Clean controller structure."],
      improvements: [
        {
          file: "src/books.controller.ts",
          lines: "12-18",
          change: "Use ParseIntPipe.",
          why: "Rejects non-numeric ids with 400.",
          doc_url: "https://docs.nestjs.com/pipes",
        },
        {
          file: "src/app.ts",
          lines: null,
          change: "Validate body",
          why: "Avoids 500",
          doc_url: "javascript:alert(1)",
        },
      ],
      technique: {
        appropriate: false,
        note: "Try/catch in every controller obscures error mapping.",
        better: "Use a global HttpExceptionFilter",
      },
      next_step: "Fix the failing spec tests and run vitest.",
    },
  };
  const box = renderEvaluation(ev, tEn);
  const text = box.textContent;
  assert.ok(text.includes("3/5"));
  assert.ok(text.includes("Not passed"));
  assert.ok(text.includes("3/5 tests passed (2 test(s) failed.)"));
  assert.ok(text.includes("Score capped at 3/5"));
  assert.ok(text.includes("Logic works partially"));
  assert.ok(text.includes("src/books.controller.ts (12-18)"));
  assert.ok(text.includes("Better fit: Use a global HttpExceptionFilter"));
  const links = [...box.querySelectorAll("a")];
  assert.equal(links.length, 1);
  assert.equal(links[0].href, "https://docs.nestjs.com/pipes");
  assert.equal(links[0].rel, "noopener noreferrer");
});

test("renderSolutionBox displays files in shrink-0 pre blocks with no innerHTML", () => {
  const sol = renderSolutionBox([{ path: "src/filter.ts", content: "<tag>const x = 1;</tag>" }], tEn);
  assert.ok(sol.textContent.includes("src/filter.ts"));
  const pre = sol.querySelector("pre");
  assert.ok(pre);
  assert.ok(pre.className.split(" ").includes("shrink-0"));
  assert.ok(pre.className.split(" ").includes("overflow-x-auto"));
  assert.equal(pre.textContent, "<tag>const x = 1;</tag>");
});

test("evalProgressPercent, evalProgressStage, latestReviewerCommand and createEvalProgress", () => {
  assert.equal(evalProgressPercent("Copiando tu proyecto y preparando el entorno"), 15);
  assert.equal(evalProgressPercent("Arrancando los servicios de la clase"), 30);
  assert.equal(evalProgressPercent("Pasando los tests oficiales de la actividad"), 50);
  assert.equal(evalProgressPercent("El instructor revisa tu código (5/5 tests pasan)"), 75);
  assert.equal(evalProgressPercent("El instructor ajusta el formato del informe"), 88);
  assert.equal(evalProgressPercent("Guardando el resultado"), 95);

  assert.equal(evalProgressStage("Copiando tu proyecto"), 0);
  assert.equal(evalProgressStage("Pasando los tests oficiales"), 1);
  assert.equal(evalProgressStage("El instructor revisa tu código"), 2);
  assert.equal(evalProgressStage("Guardando el resultado"), 3);

  assert.equal(latestReviewerCommand([
    { role: "preparer", detail: "npm install" },
    { role: "reviewer", detail: "cat src/coupons.service.ts" },
  ]), "cat src/coupons.service.ts");
  assert.equal(latestReviewerCommand([{ role: "app", detail: "Tests oficiales" }]), "");

  const progress = createEvalProgress(tEn);
  const bar = progress.node.querySelector(".eval-progress-bar");
  assert.ok(progress.node.classList.contains("hidden"));

  progress.update({ running: true, step: "Pasando los tests oficiales de la actividad", commands: [] });
  assert.equal(progress.node.classList.contains("hidden"), false);
  assert.equal(bar.getAttribute("aria-valuenow"), "50");
  assert.ok(progress.node.textContent.includes("50%"));
  assert.ok(progress.node.textContent.includes("✓ Environment"));

  progress.update({
    running: true,
    step: "El instructor revisa tu código (15/15 tests pasan)",
    commands: [{ role: "reviewer", detail: "vitest run src/coupons.spec.ts" }],
  });
  assert.equal(bar.getAttribute("aria-valuenow"), "75");
  assert.ok(progress.node.textContent.includes("Running: vitest run src/coupons.spec.ts"));

  progress.update({ running: false, step: "", commands: [] });
  assert.equal(progress.node.classList.contains("hidden"), true);
  assert.equal(bar.getAttribute("aria-valuenow"), "0");
});

test("evalProgressPercent, evalProgressStage and createEvalProgress match neutral stage codes regardless of stepText language", () => {
  assert.equal(evalProgressPercent("Préparation de l'environnement", "prepare"), 15);
  assert.equal(evalProgressPercent("Démarrage des services", "services"), 30);
  assert.equal(evalProgressPercent("Exécution des épreuves officielles", "tests"), 50);
  assert.equal(evalProgressPercent("Revisão do código pelo instrutor", "reviewing"), 75);
  assert.equal(evalProgressPercent("Ajuste du format du rapport", "retrying"), 88);
  assert.equal(evalProgressPercent("Salvando o resultado", "saving"), 95);

  assert.equal(evalProgressStage("Préparation", "prepare"), 0);
  assert.equal(evalProgressStage("Serviços", "services"), 0);
  assert.equal(evalProgressStage("Épreuves", "tests"), 1);
  assert.equal(evalProgressStage("Revisão", "reviewing"), 2);
  assert.equal(evalProgressStage("Nouvelle tentative", "retrying"), 2);
  assert.equal(evalProgressStage("Enregistrement", "saving"), 3);

  const progress = createEvalProgress(tEn);
  const bar = progress.node.querySelector(".eval-progress-bar");
  progress.update({ running: true, step: "Exécution des épreuves officielles", stage: "tests", commands: [] });
  assert.equal(bar.getAttribute("aria-valuenow"), "50");
  assert.ok(progress.node.textContent.includes("50%"));
  assert.ok(progress.node.textContent.includes("✓ Environment"));

  progress.update({
    running: true,
    step: "Revisão do código pelo instrutor",
    stage: "reviewing",
    commands: [{ role: "reviewer", detail: "pytest -q" }],
  });
  assert.equal(bar.getAttribute("aria-valuenow"), "75");
  assert.ok(progress.node.textContent.includes("Running: pytest -q"));

  progress.update({ running: true, step: "Salvando o resultado", stage: "saving", commands: [] });
  assert.equal(bar.getAttribute("aria-valuenow"), "95");
  assert.ok(progress.node.textContent.includes("✓ Code review"));
});

test("collapsed questions panel keeps class-box clipped and class-panel scrollable", () => {
  const panelSrc = readFileSync(join(WEB, "session/class-panel.js"), "utf8");
  const shellSrc = readFileSync(join(WEB, "shell.js"), "utf8");
  assert.ok(panelSrc.includes("in-data-[collapsed=false]:in-data-[questions=collapsed]:md:overflow-y-auto"));
  assert.ok(shellSrc.includes("data-[collapsed=false]:in-data-[questions=collapsed]:md:overflow-hidden"));
});
