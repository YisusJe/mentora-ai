# Contributing to Mentora AI

Thank you for your interest in contributing to **Mentora AI**! Mentora AI is **Source-Available (Non-Commercial)** software, and community pull requests for bug fixes, features, languages, and character packs are warmly welcomed.

## Contribution Licensing

By submitting a pull request or other contribution to this repository, you agree that your contribution is provided under the terms of the **PolyForm Noncommercial License 1.0.0 (`PolyForm-Noncommercial-1.0.0`)** in [`LICENSE`](LICENSE). See [`NOTICE`](NOTICE) for additional copyright information.

## Development Setup

1. Create a Python 3.12 virtual environment and install dependencies:

   ```powershell
   py -3.12 -m venv .venv
   # CPU-only PyTorch is enough for the fast test suite:
   .\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

   For full local GPU voice inference, install CUDA PyTorch (`cu126`) before `requirements.txt` as shown in [`README.md`](README.md).
2. Install **Node.js >= 20.19** (used only to run `node --test`; the frontend has zero `npm` dependencies).
3. To preview the UI without a GPU, AI key, or Docker, run:

   ```powershell
   .\.venv\Scripts\python.exe scripts/demo_server.py
   ```

## Required Checks Before Opening a Pull Request

Run every check below from the repository root and confirm all pass:

```powershell
# Python fast test suite (mocked models, LLM, and Docker)
.\.venv\Scripts\python.exe -m pytest

# Frontend JS tests and static UI invariants
node --test tests/js/

# Verify committed web/styles.css matches web/styles/app.css
.\.venv\Scripts\python.exe scripts/tailwind.py check

# Audit public files for privacy terms, host paths, and English-only code/docs
.\.venv\Scripts\python.exe scripts/check_privacy.py
```

If you modify `web/styles/app.css`, `web/index.html`, or CSS utility classes in `web/**/*.js`, rebuild the committed stylesheet before committing:

```powershell
.\.venv\Scripts\python.exe scripts/tailwind.py build
```

## Coding Rules

- **Strict English:** All Python/JS/YAML comments, docstrings, identifiers, commit messages, and documentation must be in English with zero Spanish diacritics (outside intentional translation files under `web/locales/`, `app/locales/`, and YAML language blocks).
- **Safe DOM construction:** Never use `innerHTML`, `outerHTML`, `insertAdjacentHTML`, or `document.write` outside `web/vendor/`. Build elements with `textContent` and the `el()` helper, and use relative ES module imports across `web/`.
- **Minimal dependencies:** Keep `requirements.txt` minimal and do not add `npm`, `anthropic`, or `openai` SDK dependencies.
- **Test-driven development (TDD):** Write a failing test first for every bug fix or behavior change, verify it fails for the expected reason, implement the minimal fix, and verify the full suite passes.
- **Privacy & security invariants:** Never commit `.env`, `data/`, personal paths, or internal notes. Respect loopback isolation, Docker hardening, and `WorkspaceTools` sandbox boundaries.

## Adding a New UI / Coaching Language

1. Create `web/locales/<lang>.json` with the exact same keys as `web/locales/en.json`, and register `{"code": "<lang>", "name": "<Native name>"}` in `web/locales/index.json`.
2. Create `app/locales/<lang>.json` matching `app/locales/en.json`, including `coach.language_name`, `coach.native_notes`, and strictly ASCII `terminal.*` messages without `)`.
3. Optionally add `<lang>:` localized entries to `app/coach/catalog.yaml`, `app/coach/curriculum.yaml`, `app/coach/interview.yaml`, and character pack `character.yaml` files (any omitted key falls back to `en`).
4. Run `node --test tests/js/` and `.\.venv\Scripts\python.exe -m pytest` to verify locale parity.

## Adding a New Character Pack

1. Create a directory under `characters/<id>/` (for public contributions) or `data/characters/<id>/` (for private local packs). The pack `<id>` must match `^[a-z][a-z0-9_-]{0,31}$`, with no symlinks, junctions, or path traversal.
2. Add the required files:
   - `character.yaml` (`name`, `description` with `en`/`es`, `voice`, `affection`, `moods` with `tone`, and `stages`; plus optional `short_name`, `whisper_names`, `bond_hint`, `conversation_rules`, `voice.default_voice`, `voice.question_tags`, `voice.deliveries`, and `moods[].stage`).
   - `persona.md` (the character's system prompt).
3. Optionally include `lines.yaml`, `avatar.yaml`, a CC0/permissively licensed `avatar.vrm` (with a clear `LICENSE.txt` for any third-party asset), and `animations/` clips. Without `avatar.vrm`, the companion column hides cleanly and the text/voice flows remain active.
4. Select your character in **Profile** or set `COACH_CHARACTER=<id>`.
