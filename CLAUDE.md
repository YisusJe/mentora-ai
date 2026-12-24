# CLAUDE.md

This file provides guidance to contributors and AI coding agents working in the **Mentora AI** repository (Source-Available Non-Commercial under `LICENSE`, `PolyForm-Noncommercial-1.0.0`).

## Project Overview

**Mentora AI** is a local, single-user web application for practicing spoken English with AI feedback (default spoken level: B2) and completing hands-on, Docker-sandboxed programming classes, built to expand into future learning domains. All speech recognition, speech synthesis, and phoneme alignment run locally on a CUDA-capable GPU (with CPU fallback); only text is sent to the configured LLM backend (`agy`, `claude`, or OpenAI-compatible HTTP). Public presentation assets and CI live in `docs/screenshots/` and `.github/workflows/ci.yml`.

Implemented capabilities:
- **Voice loop & free conversation** (faster-whisper STT, Kokoro TTS, dual-role Interlocutor + Coach feedback).
- **Mock interviews** (interviewer profiles, immersion mode, end-of-session report) and **interview Coach lessons** (curriculum cards, guided practice, scoring).
- **Measured pronunciation coaching** (wav2vec2 phoneme alignment, weak-sound history with levels 1-20, practice sentences and attempt scoring).
- **Story bank** (projects with facts read from GitHub/local folders/summaries, drafted STAR stories, redaction of private project names, leveled practice rounds, and integration with mock interviews).
- **Transcript correction** (edit Whisper's transcription on the last turn to re-run the partner reply, Coach feedback, and phoneme verdicts).
- **3D animated companion** (replaceable character packs under `characters/<id>/` and `data/characters/<id>/` with optional VRM avatar, lip-sync, facial expressions, per-character voice styling, mood/relationship tracking, and isolated conversation memories; see "Character Pack & Companion System").
- **Programming classes (C1a-C1d, C2)**: official-docs-grounded course routes (C1a), sandboxed Docker preparation with package rules and automated verification (C1b), interactive instructor sessions with narration and app controls (C1c), isolated code evaluation with reference-solution unlock (C1d), and local AWS emulation from trusted service recipes (C2).
- **UI redesign** (`web/`): buildless ES modules, Tailwind CSS 4 compiled to `web/styles.css`, `en`/`es` UI locales, and responsive wide/medium/narrow layouts.

Remaining planned areas include creative gym/extras.

## Commands

Run from the repository root in PowerShell (install PyTorch CUDA first so pip does not pull the CPU-only wheel):

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cu126
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

- **External prerequisites**: `espeak-ng` (installed separately at `C:\Program Files\eSpeak NG` on Windows), `ffmpeg`, and at least one LLM backend (`claude` CLI, `agy` CLI, or an OpenAI-compatible HTTP endpoint configured via `.env` or environment variables). Docker Desktop is required for programming classes (C1b-C1d, C2).
- **Run the server**: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --host ::1 --port 8000`
  - First visit in a browser must use the startup URL printed to the console: `http://coach.localhost:8000/key/<key>` (sets the `coach_key` cookie; see "API Key & Loopback Isolation").
- **Fast tests** (no models, no LLM calls, no real Docker or VS Code launches): `.\.venv\Scripts\python.exe -m pytest`
  - `tests/conftest.py` blocks real `os.startfile`/`subprocess.Popen` in `app/classes/workspace.py` and wires `FakeDocker` with `tmp_path`.
- **Single test**: `.\.venv\Scripts\python.exe -m pytest tests/test_practice.py::test_retry_reanswers_same_question_without_advancing -v`
- **Real Docker tests** (Docker Desktop running): `.\.venv\Scripts\python.exe -m pytest -m docker`
- **Real voice-model tests** (GPU): `.\.venv\Scripts\python.exe -m pytest -m models`
- **Official-docs network tests** (no LLM calls): `.\.venv\Scripts\python.exe -m pytest -m network`
- **Real LLM CLI tests** (consumes subscription quota; run individually): `.\.venv\Scripts\python.exe -m pytest tests/test_brain_claude_real.py -m claude` (also `tests/test_classes_real.py`, `tests/test_prepare_real.py`, `tests/test_class_instructor_real.py` with `-k` and `-v -s`).
- **Real OpenAI-compatible endpoint test** (opt-in; may consume API credits, skipped when unconfigured): `.\.venv\Scripts\python.exe -m pytest tests/test_brain_openai_real.py -m openai`
- **Frontend tests** (Node >= 20.19, zero npm dependencies): `node --test tests/js/`
  - Covers pure JS modules, repo rules (no `innerHTML`, relative imports, locale key parity, element IDs), and full-page checks against a fake browser in `tests/js/support/`.
- **Demo server** (no GPU, no LLM, no API key; listens on `127.0.0.1:8001`): `.\.venv\Scripts\python.exe scripts/demo_server.py` (`--port`, `--data-dir`; default data dir is `data/demo/`). Uses fake STT/TTS/brain/Docker; VS Code and terminal actions only log. Manual UI checklist: `docs/ui-checklist.md`.
- **Headless Chrome checks** (against the demo server, not part of `node --test`): `node --experimental-websocket scripts/browser-checks/<script>.mjs ...` (see `scripts/browser-checks/README.md`).
- **Tailwind CSS** (standalone binary downloaded to gitignored `.tools/` and SHA-256 verified): `.\.venv\Scripts\python.exe scripts/tailwind.py build` (`watch`, `check`, `install`). `web/styles.css` is committed; rebuild it whenever styles or classes change.

### Privacy & Public Export Tools

- **Automated privacy & English-comment tests**: `tests/test_privacy.py` (runs inside `pytest`). Guards against leaked personal terms, internal paths, and non-English comments.
- **Privacy auditor**: `.\.venv\Scripts\python.exe scripts/check_privacy.py`
  - Flags: `--root <dir>`, `--blocklist <path>` (optional gitignored default `data/privacy-terms.txt`), `--require-blocklist` (fails closed if missing)
- **Public exporter**: `.\.venv\Scripts\python.exe scripts/export_public.py`
  - Flags: `--dry-run`, `--out <dir>`, `--force`, `--blocklist <path>`, `--require-blocklist`
  - Exports tracked files filtered by `PUBLIC_EXCLUDES` (excludes internal specs/design notes, local experiment folders, agent/worktree/tooling directories `.superpowers/`, `.claude/`, `.worktrees/`, `.tools/`, and runtime `data/`, while allowing `docs/screenshots/`).
- **CI workflow**: `.github/workflows/ci.yml` runs `node --test tests/js/`, `scripts/tailwind.py check`, `scripts/check_privacy.py`, `scripts/export_public.py --dry-run`, and `pytest -q`.

## Configuration

Environment variables use the `COACH_` prefix (`app/config.py`). An optional gitignored `.env` file in the repository root (see `.env.example`) is also read by `load_settings()` without ever mutating `os.environ`; real environment variables always take precedence.

| Variable | Default | Purpose |
|---|---|---|
| `COACH_DATA_DIR` | `<repo>/data` | SQLite DB (`app.db`), `app_key.txt`, local character packs (`characters/`), class prep dirs |
| `COACH_LEVEL` | `B2` | Target English level injected into prompts |
| `COACH_CHARACTERS_DIR` | `<repo>/characters` | Built-in character packs root (local overrides/custom packs live in `<COACH_DATA_DIR>/characters/`) |
| `COACH_CHARACTER` | `maya` | Active character pack ID (overrides saved `profile.character_id` when explicitly set) |
| `COACH_BRAIN_PROVIDER` | `agy` | Active AI backend: `agy`, `claude`, or `openai` (switchable via `/api/brain`; auto-selects first available engine if unset) |
| `COACH_INTERLOCUTOR_MODEL` / `_EFFORT` | `claude-haiku-5-5` / `low` | Fast conversational/instructor model for `claude` |
| `COACH_COACH_MODEL` / `_EFFORT` | `sonnet` / `low` | Analytical model for Coach feedback, reports, courses, and class agents |
| `COACH_AGY_INTERLOCUTOR_MODEL` / `_EFFORT` | `gemini-4-hydrogen` / `low` | Fast model for `agy` |
| `COACH_AGY_COACH_MODEL` / `_EFFORT` | `gemini-4-carbon` / `low` | Analytical model for `agy` |
| `COACH_CLAUDE_TIMEOUT_S` / `COACH_AGY_TIMEOUT_S` | `20.0` / `30.0` | Default per-turn CLI timeout |
| `COACH_OPENAI_BASE_URL` | `""` | Base URL for OpenAI-compatible `/chat/completions` (`http`/`https`; trailing `/chat/completions` stripped) |
| `COACH_OPENAI_API_KEY` | `""` | Optional bearer token for `openai` (never exposed in `repr(Settings)`, errors, or CLI subprocesses) |
| `COACH_OPENAI_MODEL` | `""` | Fallback model for both Interlocutor and Coach when role-specific OpenAI models are unset |
| `COACH_OPENAI_INTERLOCUTOR_MODEL` / `_EFFORT` | `""` / `""` | Fast model and optional `reasoning_effort` for `openai` (model falls back to `COACH_OPENAI_MODEL`) |
| `COACH_OPENAI_COACH_MODEL` / `_EFFORT` | `""` / `""` | Analytical model and optional `reasoning_effort` for `openai` (model falls back to `COACH_OPENAI_MODEL`) |
| `COACH_OPENAI_TIMEOUT_S` | `60.0` | Default per-turn HTTP timeout in seconds for `openai` |
| `COACH_OPENAI_MAX_TOOL_ROUNDS` | `40` | Maximum tool-calling rounds per agent turn for `openai` (`1..200`) |
| `COACH_WHISPER_MODEL` / `_DEVICE` | `large-v3-turbo` / `cuda` | STT model and device (`cuda` or `cpu`) |
| `COACH_TTS_VOICE` | `af_heart` | Default Kokoro voice fallback (precedence: saved `companion_voices` row -> explicit `COACH_TTS_VOICE` -> `character.yaml` `voice.default_voice` -> `af_heart`) |
| `COACH_PHONEME_DEVICE` | `cuda` | wav2vec2 phoneme model device (`cuda` or `cpu`) |
| `COACH_CLASSES_DIR` | `~/Desktop/coach-classes` | Root folder for delivered programming classes (must not contain `cmd.exe` metacharacters `" % ! ^ & \| < >`) |

## Architecture & Security Invariants

### LLM Backend (`app/brain/`)
- **Never add the `anthropic` or `openai` SDKs, and never require an API key for CLI backends.** All LLM calls go through `Brain` (`open_session` -> `send`/`redo_last`, and `open_agent` for tool-scoped course/class agents), implemented by three providers wrapped in `switchable.py` and mocked by `fake.py`:
  - `agy` (`agy_cli.py`/`agy_agent_cli.py`): local Antigravity headless CLI.
  - `claude` (`claude_cli.py`/`agent_cli.py`): local Claude Code headless CLI.
  - `openai` (opt-in, `openai_api.py`/`openai_agent.py`/`workspace_tools.py`): direct `httpx` `/chat/completions` client (`follow_redirects=False`, `trust_env=False`, strict deadlines, secret scrubbing) plus sandboxed `WorkspaceTools` (`Read`, `Glob`, `Grep`, `Write`, `Edit`) and in-process `ToolServer`. `openai_available()` requires a valid `COACH_OPENAI_BASE_URL` and non-empty Interlocutor and Coach models; `load_services` auto-selects `openai` when `agy` and `claude` are unavailable.
- **Subscription protections (do not remove):**
  - `claude_cli.py` strips `SCRUBBED_ENV_VARS` (case-insensitively on Windows, including `ANTHROPIC_API_KEY`, `COACH_OPENAI_API_KEY`, and related billing env vars) so the CLI never bills an API silently.
  - `agy_cli.py` strips `AGY_SCRUBBED_ENV_VARS` (including `COACH_OPENAI_API_KEY`) for the same reason.
  - `.env` loading in `app/config.py` never mutates `os.environ`, keeping `COACH_OPENAI_API_KEY` isolated from CLI subprocesses.
  - **Never pass `--bare`** (API-key-only mode), `--dangerously-skip-permissions`, `--allow-dangerously-skip-permissions`, or `bypassPermissions`.
  - In `claude_cli.py`, an `is_error` response retires the subprocess so the next turn reopens from clean history.
  - Agent sessions (`agent_argv`, `check_init`, and `OpenAIAgentSession` / `WorkspaceTools`) fail closed: `--restricted`, `--strict-mcp-config`, `--permission-prompts none`, `--no-session-persistence`, never `--safe-mode` (which disables MCP), never `Bash`, `PowerShell`, `WebFetch`, `WebSearch`, `Task`, or `Agent` (`NEVER_TOOLS`), and strict workdir confinement blocking traversal, symlinks/junctions, and app-owned config files.

### Origin, Host, and API Key Isolation
- `TrustedHostMiddleware` restricts `Host` headers to `ALLOWED_HOSTS` (`localhost`, `127.0.0.1`, `[::1]`, `coach.localhost`, any port) to block DNS rebinding (HTTP 400 otherwise, including WebSockets). Only tests override `allowed_hosts`.
- `require_origin` (`app/origin.py`) rejects mutating requests (`POST`, `PUT`, `DELETE`) on protected routes and `/ws/session` when an `Origin` header is present and does not match `Host` (HTTP 403). Requests without `Origin` are allowed.
- **API key & IPv6 loopback (`app/access.py`)**: Student class containers can reach the host's `127.0.0.1` via `host.docker.internal` and could spoof `Host`/`Origin`. Two barriers prevent access:
  1. When key enforcement is enabled (`require_key=True`, the default outside tests/demo), the server refuses requests (HTTP 503) unless bound to `::1` (`--host ::1`).
  2. `KeyMiddleware` requires the `coach_key` cookie matching `data/app_key.txt` (constant-time comparison) on `/api/*` (401) and `/ws/*` (close code `1008`). The cookie is scoped to `coach.localhost` so browsers do not send it to student apps on `localhost:<port>`. `/` and `/key/{key}` on other hosts redirect (303) to `coach.localhost`.

### Voice, Pronunciation & Feedback
- **Local-only audio**: faster-whisper, Kokoro (`kokoro==0.9.4` pinned for `KokoroStyler` hooks), and wav2vec2 (`facebook/wav2vec2-lv-60-espeak-cv-ft`, fp16, CPU fallback) run locally.
- **Doubtful words**: Low-confidence Whisper tokens (below `DOUBTFUL_PROB`, excluding fillers) are marked doubtful unless phoneme similarity (`>= CONFIRM_SIMILARITY`) confirms them. The Coach must not penalize doubtful words.
- **Two parallel roles per turn**: Interlocutor (fast, in-character plain text) and Coach (stronger, JSON feedback). Coach never blocks the Interlocutor's reply. One-shot JSON tasks use `app/coach/oneshot.py` (`ask_json` / `ask_session_json`) with session cleanup and one retry.
- **Measured pronunciation (`app/voice/pronounce.py`)**: Claude never hears audio. Phonemes are DP-aligned against espeak-ng forms, weak forms, and Kokoro default pronunciations (plus small mixed forms for non-acronym words). Max 3 issues/turn (`MAX_ISSUES_PER_TURN`), skipping function words and twice-marked false alarms (`FALSE_ALARM_LIMIT`).
  - `app/coach/catalog.yaml` defines 14 editable categories (`initial_consonant` has `only_in_corrections: true`).
  - `misheard` proposals (`{"heard", "meant"}`, up to 3 heard words) are verified phonemically before recording.
  - Word mastery runs 1-20 in SQLite (`pron_words`, `display` preserves original casing): start 3, +3 practice hit, -4 miss (min 1), +2 spoken hit, max +6 net/day. `study_days` is append-only so deleting a word does not erase a studied day. `SoundStat.status` emits neutral codes (`weak`, `improving`, `mastered`) localized by the browser.
  - Practice sentences (6-14 words requested, up to 18 accepted) are cached in `pron_sentences`.
- **Prompts (`app/coach/prompts/*.md`)**: `string.Template` files (`$$` for literal `$`). Modes are assembled in `app/coach/modes.py` (`conversation_config`, `interview_config`, `prepare_lesson`, `story_config`, `class_config`). Tag stripping runs `split_avatar_tags` before `strip_control_tags` so `[face:...]`/`[move:...]` never hide `[REPEAT]`. Key prompt templates include `companion_memories.md`, `class_preparer.md`, `class_instructor.md`, and `class_reviewer.md`, while character personas live in each pack's `persona.md`.
- **Interview & lesson flows**: Mock interviews run 3-8 questions with `[ANSWER k/N]`, `[WRAP_UP]`, `[REPEAT]` (excluded from count and report, never deleted), and retry without advancing. Coach lessons load from `app/coach/curriculum.yaml` (keep `id` values stable; stats key on them). Immersion mode is UI-only; the server always emits per-turn `feedback`.

### Story Bank & Transcript Correction
- **Story bank (`app/projects/reader.py`, `app/coach/stories.py`, `app/coach/storybank.py`, `app/stories_api.py`)**:
  - Project sources (max 8): GitHub (read-only `gh api --method GET`, no tokens stored), local absolute folder (no symlink/junction traversal, skips ignored/hidden dirs except `.github`, checks local `.git` before running `git log`), or written summary. Reads docs, Mermaid diagrams, dependency files, commit messages, and PR bodies only — never source code. Raw fetched text is never persisted.
  - Private names (`private_names`, up to 30/project) are matched case-, accent-, and apostrophe-insensitively on word boundaries. They are filtered out of proposed facts, rejected in drafts, blocked in manual edits (422), and never sent to interviewers — only the Coach sees them to emit `private_name` warnings alongside `blame` and `ai_overclaim`.
  - Story rounds progress levels 1-20 with tiered help (`full` 1-7, `cues` 8-14, `none` 15+).
- **Transcript correction (`app/coach/correction.py`, `web/session/correction.js`, `diff.js`)**:
  - Allowed only on the latest turn once feedback is visible (max 8000 chars). Diffs against Whisper's original word tokens (`_LastTurn.words`), re-runs the partner via `redo_last` (reopening CLI history without the bad exchange), re-aligns raw cached phonemes (`_LastTurn.phones`) with `corrections=True`, undoes old error/history records (`unrecord_errors`, `undo_pron_attempt`), and emits per-word verdicts (`whisper_error`, `pronunciation_error`, `not_pronunciation`, `unchecked`).

### Programming Classes (C1a-C1d, C2)
- **Technologies (`app/coach/technologies.yaml`)**: Editable catalog defining `docs` domains, `image`, `packages`, `services` (e.g. Postgres with `POSTGRES_PASSWORD: coach`, Redis, or recipe-backed AWS Emulator), `builds_on`, `commands` (`install`, `test`, optional `dev`), `vocabulary`, `apt`, `ports`, `env`, and `test_runner` (`vitest`). `clean_domain` rejects IPs and open-publishing sites (e.g. `github.com`, `npmjs.com`, `medium.com`, `stackoverflow.com`, `reddit.com`).
- **Docs & MCP tool server (`app/classes/docs.py`, `app/classes/tool_server.py`)**:
  - The app fetches official docs (never Claude), failing closed: HTTPS only, exact allowlisted domains, certifi TLS, `trust_env=False`, max 3 checked redirects, 3 MB limit, HTML sanitized to text + allowlisted links.
  - Stdio MCP server named `clase` (`mcp__clase__*`) configured via `COACH_DOC_DOMAINS`, `COACH_TOOL_LOG`, and (for Preparer/Reviewer) `COACH_CLASS_CONFIG`. Exposes `read_doc`, `doc_links` (max 60 calls), plus `run` and `install` (max 80 calls) when enabled. Outputs are marked as untrusted data. Tool server sets `NoDefaultCurrentDirectoryInExePath=1` and requires an absolute `.exe` path outside the class folder.
- **Course planning (C1a, `app/classes/courses.py`, `planner.py`, `app/store/courses.py`)**: 4-6 starting questions and 8-15 classes per route. Every `doc_url` saved on a class must pass `allowed_url` and appear as an `ok: true` `read_doc` entry in that session's tool log.
- **Preparation (C1b, `app/classes/preparation.py`, `docker.py`, `box.py`, `packages.py`, `workspace.py`, `verify.py`)**:
  - **Layout B**: `<COACH_CLASSES_DIR>/<tech>/<NN-slug>/` contains only `.vscode/settings.json` (disabling git/tasks/auto-execution) and `project/`. Docker containers, the Preparer, and the student terminal only mount `project/` (prevents Windows 8.3/case-insensitive submount bypasses). App-owned files (`.vscode/settings.json`, `.npmrc`) are rewritten and agent config files (`CLAUDE.md`, `.mcp.json`, `.claude/`, `.devcontainer/`, etc.) and symlinks/reparse points are stripped/rejected before verification and delivery.
  - **Docker hardening & naming**: One `--rm` container per command as `node` with `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`, `--memory 2g`, and no host env vars. All resources use the `coach-class` prefix and labels `coach.class=1`, `coach.app=<12-hex hash of data_dir>`, plus `coach.prep=<prep_id>` (or `coach.eval=<eval_id>`). Preparer runs on an `--internal` network with no internet.
  - **Package rules (`packages.py`)**: Only the app runs networked npm installs, using `--ignore-scripts`, `--strict-peer-deps`, `--before` (14-day release age cutoff), exact versions, and registry/integrity lockfile checks (`lock.sha256`). Student `.npmrc` sets `min-release-age=14`. Unlisted packages pause the class in `needs_approval` until approved/denied.
  - **Verification & delivery**: Preparer writes `.coach/class.json`, `.coach/solution/`, `ACTIVITY.md`, and tests, ending with `DONE`, `BLOCKED: ...`, or `NEEDS_PACKAGE: {...}`. The app verifies with `npm ci` + Vitest twice (`app/classes/testrun.py`, writing JSON output to `.coach-report.json`): passing cleanly with the solution, failing cleanly without, and rejecting suite-level crashes outside individual tests. On delivery, `.coach/class.json`, `.coach/solution/`, `starter/`, `compose.yaml`, and `terminal.cmd` move to `data/classes/<prep_id>/`; `.d.ts` files are copied to `project/node_modules`. VS Code opens with `code --profile "Coach Classes" <root>`.
  - **Concurrency, limits & recovery**: One preparation runs app-wide (`PREPARE_KEY`); startup Docker sweeps hold `STARTUP_KEY` (returning 409 until done) and clean orphaned `coach.prep` resources and unused `coach-class-<prep_id>-deps` volumes. `PREPARE_TIMEOUT_S = 1200`, `MAX_FIX_ROUNDS = 2` (only if `>= 60s` remain), `RUN_TIMEOUT_S = 300`, `SHUTDOWN_WAIT_S = 30`. Per-project/story/env/course operations serialize via `Services.busy` (returning 409 on conflict).
- **Interactive class session (C1c, `app/classes/teaching.py`, `environment.py`, `app/classroom_api.py`)**:
  - Opens `ready`/`passed` classes in mode `class` with the instructor persona (no tools, no solution access, professional register). Prompt wraps content as untrusted data (`CLASS_PROMPT_MAX = 60000`).
  - Typed questions (`ask`) go only to the instructor (no `turns` row, no Coach/pronunciation, invalidates prior spoken turn correction). Narration (`GET /api/classes/{id}/speech`) is read server-side from saved content. Spoken TTS strips code blocks/markdown via `speakable()`.
  - Technologies with `commands.dev` render a profiled `dev` service (ports bound to `127.0.0.1`, logs captured by Docker so Windows console buffering cannot stall watch mode). `compose.yaml` and `terminal.cmd` are regenerated from DB state before use. Stopping the environment (`compose down`, never `-v`) cleans up only anonymous 64-hex volumes while keeping the external dependency volume.
- **Evaluation (C1d, `app/classes/evaluation.py`, `review.py`, `app/evaluate_api.py`)**:
  - Copies `project/` to a temp dir, strips agent configs, clones the deps volume (`coach.eval=<eval_id>`), overlays official tests from `prep_dir/starter/`, runs tests (`.coach-report.json`), then opens the Reviewer agent with **no web tools** (`doc_domains=()`, `files="read"`, `mcp__clase__run` only; `EVAL_TIMEOUT_S = 360`, max 1 retry).
  - `parse_review` enforces `FAILING_TESTS_MAX_SCORE = 3` in code whenever official tests fail, are missing, or time out. Passing (`score >= 4`) unlocks `GET /api/classes/{id}/solution` (403 otherwise); passing status and best score never regress.
  - One evaluation per class at a time; orphaned `coach.eval` volumes are swept on finish, shutdown, and startup recovery.
- **AWS local classes (C2, `app/classes/service_recipes.py`)**:
  - Closed recipe registry (`SERVICE_RECIPES["aws-emulator"]`) built from Amazon Linux 2023 + official LTS RPM. Uses shared network namespace (`share_network=True`, `network_mode: service:aws`, `container:coach-class-...`), UID `1000` `.aws` config volume mounted `:ro`, health check on `/__admin/health`, and verified TLS (`NODE_EXTRA_CA_CERTS`, `AWS_ENDPOINT_URL=https://127.0.0.1:9297`).

### Character Pack & Companion System
- **Pack discovery & safety (`app/coach/character.py`)**: Built-in packs live in `characters/<id>/` (`COACH_CHARACTERS_DIR`; default built-in `maya` — Maya Brooks, with bundled CC0 `avatar.vrm` and `LICENSE.txt`), and local/override packs live in `<COACH_DATA_DIR>/characters/<id>/` (a local pack with the same ID overrides the built-in pack). IDs must match `^[a-z][a-z0-9_-]{0,31}$`, and all pack paths reject symlinks, Windows junctions, and path traversal.
- **Pack structure**: Required files are `character.yaml` (`name`, `description`, `voice`, `affection`, `moods`, `stages`, plus optional `short_name`, `whisper_names`, `bond_hint`, `conversation_rules`, `voice.default_voice`, `voice.question_tags`, `voice.deliveries`, and `moods[].stage`) and `persona.md` (character system prompt); optional files are `lines.yaml`, `avatar.yaml`, `avatar.vrm`, and `animations/` clips. Without `avatar.vrm`, the app works normally with the companion column/strip hidden.
- **Precedence**: Startup active character resolves `COACH_CHARACTER` (when explicitly set) -> saved `profile.character_id` -> `maya` -> first discovered pack. Voice choice resolves saved `companion_voices` row for that character -> explicit `COACH_TTS_VOICE` -> `voice.default_voice` in `character.yaml` -> `af_heart`.
- **Voice, bond, memories & UI**: Supports Kokoro `VoiceStyle` adjustments (pitch, expressiveness, tape-resampled timbre, punctuation pauses, rising question tags, per-face deliveries), viseme lip-sync, stateless mood/affection/stage calculation (`app/coach/bond.py`, affection 0-200, with `Mood.tone` driving the affection bar's `data-tone` attribute), and per-character conversation memories (`app/coach/memories.py`, prompt `app/coach/prompts/companion_memories.md`, table `companion_memories`, capped at 200 stored per character / 40 in prompt). Frontend modules live in `web/companion/` (`character.js` Profile switcher, `brain.js`, `companion.js`, `bond.js`, `greeting.js`, `standing.js`, `voice.js`) using neutral `companion` CSS tokens (`--companion-top`, `--companion-bottom`, `data-tone`).

### Frontend (`web/`) & Storage (`data/app.db`)
- **Buildless ES modules** served at `/static` with `Cache-Control: no-cache`; vendored dependencies (`three`, `three-vrm`) live in `web/vendor/` (never a CDN).
- `index.html` -> `app.js` -> `boot.js` -> `shell.js`. Folders: `components/`, `screens/` (must not import each other), `session/` (must not import `screens/`), `companion/`, `avatar/`, `styles/app.css` -> `styles.css`.
- **UI rules**: Never use `innerHTML`, `outerHTML`, `insertAdjacentHTML`, or `document.write` outside `vendor/` (use `textContent` via `el`). Write complete Tailwind classes using theme tokens. Use relative ES imports. All browser UI copy lives in `web/locales/en.json` and `web/locales/es.json` via `t()`.
- **Responsive breakpoints** (`md` = 860 px, `lg` = 1100 px): wide shows companion left column + chat center + feedback right; medium moves companion to a top strip; narrow uses a single column with a modal feedback bottom sheet, collapsible class/story/lesson panel, and Summary/Chat toggle. Push-to-talk captures the pointer and supports swipe-left (`80 px`) to cancel; Space activates focused buttons inside feedback/class areas. Accessibility requires `FOCUS_RING`, icon-button labels, >= 44 px touch targets, and 4.5:1 contrast.
- **SQLite (`data/app.db`)**: Additive migrations only (`CREATE TABLE IF NOT EXISTS`, `_ensure_column` in `app/store/db.py`). Never delete/recreate user data. Stores profile (including `profile.character_id`), sessions, turns, lessons, pronunciation tables (`pron_words`, `pron_attempts`, `study_days`, `pron_false_alarms`, `pron_sentences`), per-character companion tables (`companion_memories`, `companion_voices`), story bank tables (`projects`, `project_sources`, `project_facts`, `stories`, `story_question_uses`, `story_rounds`), and class tables (`courses`, `course_classes`, `approved_packages`, `class_commands`, `class_evaluations`).

## API Overview

All `/api/*` and `/ws/*` routes enforce loopback binding (503 if not `::1`) and the `coach_key` cookie (401 / WS 1008) when `require_key=True`. Mutating endpoints enforce `require_origin` (403 on mismatched `Origin`).

- **WebSocket `/ws/session`**:
  - Client sends: `start` (`conversation`, `interview`, `lesson`, `story`, `class`), `turn` (`retry`, `audio_b64`, max 310 s), `help_opened`, `correct` (`turn_id`, `text`), `section` (`index`), `ask` (`text`, 1-2000 chars), `end`.
  - Server emits: `session`, `reply_text` (`replaces?`), `reply_audio` (`audio_b64|null`, `visemes`), `class`, `transcript` (`doubtful`), `transcript_corrected`, `feedback` (`pronunciation`, `warnings`, `changes?`), `progress`, `report_pending`/`report`, `lesson_pending`/`lesson`, `lesson_result_pending`/`lesson_result`, `story`, `story_result_pending`/`story_result`, `practice_words`, `no_speech`, `error`, `ended`.
- **Core (`app/main.py`)**: `GET /`, `GET /key/{key}`, `GET /api/health`, `GET|PUT /api/brain`, `GET|PUT /api/profile`, `POST /api/profile/vocabulary`, `GET /api/interview-options`, `GET /api/lessons`, `GET /api/tts`.
- **Pronunciation (`app/main.py`)**: `GET /api/pronunciation/words`, `DELETE /api/pronunciation/words/{id}`, `POST /api/pronunciation/words/{id}/said-well`, `GET /api/pronunciation/words/{id}/clip`, `GET /api/pronunciation/words/{id}/sound`, `GET /api/turns/{id}/clip`, `POST /api/pronunciation/sentence`, `POST /api/pronunciation/attempt`.
- **Companion (`app/companion_api.py`)**: `GET /api/characters`, `PUT /api/character`, `GET /api/companion`, `GET /api/companion/memories`, `DELETE /api/companion/memories/{memory_id}`, `GET /api/avatar/config`, `GET /api/avatar/model`, `GET /api/avatar/animations/{name}`, `GET /api/companion/voices`, `PUT /api/companion/voice`, `GET /api/companion/say`.
- **Story bank (`app/stories_api.py`)**: `GET|POST /api/projects`, `PUT|DELETE /api/projects/{id}`, `POST /api/projects/{id}/sources`, `DELETE /api/projects/{id}/sources/{source_id}`, `POST /api/projects/{id}/read`, `POST /api/projects/{id}/facts`, `PUT|DELETE /api/projects/{id}/facts/{fact_id}`, `GET|POST /api/stories`, `POST /api/stories/{id}/questions`, `POST /api/stories/{id}/draft`, `PUT|DELETE /api/stories/{id}`, `POST /api/stories/{id}/redo`, `POST /api/stories/{id}/approve`.
- **Courses (`app/classes_api.py`)**: `GET /api/technologies`, `GET /api/courses/{id}/activity`, `POST /api/courses`, `POST /api/courses/{id}/questions`, `POST /api/courses/{id}/route`, `POST /api/courses/{id}/classes`, `DELETE /api/courses/{id}/classes/{class_id}`, `PUT /api/courses/{id}/order`, `DELETE /api/courses/{id}`.
- **Preparation (`app/prepare_api.py`)**: `GET /api/classes/{id}`, `POST /api/classes/{id}/prepare` (202), `POST /api/classes/{id}/package` (202), `POST /api/classes/{id}/vscode` (204), `POST /api/classes/{id}/terminal` (204).
- **Classroom (`app/classroom_api.py`)**: `GET /api/classes/{id}/speech`, `GET /api/classes/{id}/app`, `POST /api/classes/{id}/app/start`, `POST /api/classes/{id}/app/stop`, `POST /api/classes/{id}/environment/stop` (204).
- **Evaluation (`app/evaluate_api.py`)**: `POST /api/classes/{id}/evaluate` (202), `GET /api/classes/{id}/evaluations/{evaluation_id}/speech`, `GET /api/classes/{id}/solution` (403 until passed).

## Conventions

- **Language policy**: Python, JavaScript, YAML comments, docstrings, and `CLAUDE.md` are written in English. Browser UI copy lives in `web/locales/{en,es}.json`. Backend error/status strings, YAML catalog UI labels, and Coach target-language notes live in `app/locales/{en,es}.json` via `app/i18n.py` (`LocaleMiddleware` resolves saved `profile.language` → `Accept-Language` → `en`, with `t()`, `warning()`, `localized_text()`).
- **Stable identifiers**: Keep the MCP server name `"clase"` (`mcp__clase__*`), the `/key/<key>` login route, and `SoundStat.status` neutral codes (`weak`, `improving`, `mastered`).
- **Environment**: Developed on Windows 11 with Python 3.12, Node >= 20.19, `ffmpeg`, `espeak-ng`, Docker Desktop, and a CUDA-capable GPU. If git behaves unexpectedly, verify `git rev-parse --show-toplevel` to ensure commands run against this repository's root.

### Adding a new language

1. Add `web/locales/<lang>.json` (matching `en.json`) and register `{ "code": "<lang>", "name": "<Native name>" }` in `web/locales/index.json`.
2. Add `app/locales/<lang>.json` (matching `en.json`, including `coach.language_name`, `coach.native_notes`, and strictly ASCII `terminal.*` without `)`).
3. Optionally add `<lang>:` translations to `catalog.yaml`, `curriculum.yaml`, `interview.yaml`, and `character.yaml` (any omitted entry falls back to `en`).

### Adding a new character

1. Create `characters/<id>/` (or `data/characters/<id>/` for a private local pack; lowercase `^[a-z][a-z0-9_-]{0,31}$`) with `character.yaml` (name, `en`/`es` description, `voice`, `affection`, `moods` with `tone`, `stages`) and `persona.md`.
2. Optionally add `lines.yaml`, `avatar.yaml`, `avatar.vrm`, and `animations/` clips inside the pack folder.
3. Select the character in Profile (or set `COACH_CHARACTER=<id>`).
