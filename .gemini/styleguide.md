# Mentora AI Code Review Guide

Review pull requests against Mentora AI's security, privacy, localization, and engineering standards.

## 1. Privacy, Licensing & Language
- **English-only repository:** Code, comments, docstrings, tests, workflows, and documentation must be in English. Only explicit Spanish locale values (`app/locales/es.json`, `web/locales/es.json`, and `es:` YAML fields) may contain Spanish.
- **No secrets or personal data:** Flag hardcoded API keys, real host user paths, personal emails, `.env` files (only `.env.example` may be tracked), or `data/` runtime artifacts.
- **Accurate licensing framing:** Mentora AI is **Source-Available (Non-Commercial)** under `PolyForm-Noncommercial-1.0.0`; do not label it as OSI Open Source.

## 2. Security & Isolation
- **No XSS in `web/`:** Never pass untrusted, user-supplied, or LLM-generated strings to `innerHTML` or `outerHTML`. Use `textContent`, DOM APIs, or the safe renderer in `web/markdown.js`.
- **Loopback & cookie boundary:** Preserve `::1` binding when key enforcement is active, `TrustedHostMiddleware`, `Origin` verification on mutating endpoints and WebSockets, and `coach_key` cookie scoping to `coach.localhost`.
- **Container & filesystem hardening:** Keep class Docker containers non-root with `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit`, `--memory`, zero host environment variables, and `--internal` networking during preparation. Enforce traversal, symlink, hardlink, and Windows junction checks across workspaces, character packs, and dotenv loading.
- **Fail-closed HTTP & secrets handling:** Keep `follow_redirects=False` and `trust_env=False` on OpenAI-compatible HTTP requests (`app/brain/openai_api.py`), preserve allowlisted HTTPS checks in `app/classes/docs.py`, never mutate `os.environ` when loading `.env`, and scrub secrets from errors, logs, and CLI subprocesses.

## 3. Frontend & Localization
- **Zero npm build tooling:** `web/` uses native browser ES modules tested with `node --test tests/js/`. Do not introduce npm packages or build steps.
- **Tailwind CSS workflow:** Edit `web/styles/app.css` and regenerate `web/styles.css` with `python scripts/tailwind.py build`; flag manual edits to `web/styles.css` that diverge from `web/styles/app.css`.
- **Parity across locales:** New visible UI strings must be added to both `web/locales/en.json` and `web/locales/es.json`; new backend user-facing strings must be added to both `app/locales/en.json` and `app/locales/es.json`.

## 4. Python Architecture & Testing
- **Deterministic fast test suite:** Default `pytest` runs must not require real GPUs, real Docker Desktop, live internet access, or paid AI APIs. Live integration tests must carry the appropriate marker (`models`, `claude`, `agy`, `network`, `docker`, `openai`).
- **Test coverage:** New features, security hardening, and bug fixes should include focused unit or integration tests in `tests/` or `tests/js/`.
- **Dependency hygiene:** Keep `requirements.txt` compatible with both CUDA and CPU-only PyTorch wheels, and keep `kokoro==0.9.4` pinned unless `app/voice/style.py` is updated and verified alongside it.
