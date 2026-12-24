# Mentora AI

A local-first AI learning platform for **spoken English** and **hands-on programming** today, built to expand into future learning domains.

[![CI](https://github.com/YisusJe/mentora-ai/actions/workflows/ci.yml/badge.svg)](https://github.com/YisusJe/mentora-ai/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](https://img.shields.io/badge/License-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)
[![Source-Available: Non-Commercial](https://img.shields.io/badge/Source--Available-Non--Commercial-orange.svg)](NOTICE)

> **Source-Available (Non-Commercial):** Mentora AI is licensed under the **PolyForm Noncommercial License 1.0.0 (`PolyForm-Noncommercial-1.0.0`)**. You are welcome to use, study, modify, and contribute pull requests for learning, personal study, research, and charitable, educational, or non-profit organizations. Commercial use and paid redistribution are prohibited; see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE) for full terms.

## Screenshots

| Conversation (Dark Mode with Maya Brooks) | Conversation (Light Mode) |
|---|---|
| ![Mentora AI Conversation Dark](docs/screenshots/conversation-desktop-dark.png) | ![Mentora AI Conversation Light](docs/screenshots/conversation-desktop-light.png) |

| Hands-On Programming Classes | Profile, Character & AI Engine Settings |
|---|---|
| ![Mentora AI Classes Dark](docs/screenshots/classes-desktop-dark.png) | ![Mentora AI Profile Dark](docs/screenshots/profile-desktop-dark.png) |

## What You Can Practice Today

### Spoken English (B2 Default, Configurable)
- **Free Conversation:** Dual-role turns with an in-character **Interlocutor** (fast reply + speech) and a parallel **Coach** (structured JSON feedback, grammar/naturalness tips, and target-language notes).
- **Mock Interviews:** Configurable interviewer profiles, immersion mode, retry without advancing, and an end-of-session report.
- **Coach Lessons:** Structured curriculum cards (`app/coach/curriculum.yaml`) with guided practice and scoring.
- **Measured Pronunciation Coaching:** Local phoneme alignment via `wav2vec2` compares your spoken phonemes against `espeak-ng` and Kokoro targets, tracks weak sounds across mastery levels `1-20`, and generates targeted practice sentences.
- **STAR Story Bank:** Extracts factual project notes from GitHub (read-only `gh api`), local folders (docs/commits only), or written summaries; drafts STAR stories; redacts private project names before interviewers see them; and runs leveled practice rounds (`full`, `cues`, `none`).
- **Transcript Correction:** Edit Whisper's transcription on the latest turn to re-run the partner reply, Coach feedback, and raw phoneme verdicts without re-recording.

### Hands-On Programming Classes
- **Docs-Grounded Course Routes:** Plans 8-15 class routes backed by an allowlisted official documentation reader (`https` only, fail-closed).
- **Docker-Sandboxed Preparation & Verification:** Prepares exercises inside isolated containers with package release-age rules (`min-release-age=14`), lockfile integrity checks, and automated Vitest verification (passing with the solution, failing without it).
- **Interactive Instructor:** Guides you through `ACTIVITY.md` sections, narrates explanations, answers questions, and manages the local app lifecycle.
- **Isolated Code Evaluation:** Evaluates your solution in a clean container against official starter tests (`score >= 4` unlocks the reference solution).
- **Local AWS Emulation:** Trusted service recipe (`aws-emulator`) with shared container networking and verified TLS for local cloud exercises.

### Customizable 3D Companion
- **Built-In Sample Pack (`characters/maya/`):** Ships with **Maya Brooks** and a bundled CC0 1.0 VRM avatar (`characters/maya/avatar.vrm`), Mixamo idle/reaction animations, viseme lip-sync, facial expressions, per-character Kokoro voice styling, mood/affection tracking, and isolated per-character memories.
- **Private Local Overrides:** Drop custom packs into `data/characters/<id>/` (gitignored) to customize personas, voices, or avatars locally without modifying tracked files.

## Extensible Vision & Roadmap

> **Future Direction:** Mentora AI is structured around modular modes, YAML catalogs, local character packs, and pluggable AI engines so it can grow beyond English and programming. Planned future directions (not yet implemented) include:
> - **New Learning Domains:** Design critiques, game development workflows, and marketing labs.
> - **More Languages:** Additional target languages alongside the existing `en` / `es` UI and backend locale system.
> - **More Character Packs:** Additional VRM companions, voice presets, and domain-specific mentors.

## Architecture & Security Highlights

```mermaid
flowchart LR
    UI["Browser UI (ES Modules + 3D VRM)"] -->|"HTTP / WS + coach_key cookie"| API["FastAPI on ::1:8000"]
    API -->|"Local Audio (GPU / CPU)"| VOICE["faster-whisper + Kokoro + wav2vec2"]
    API -->|"OpenAI HTTP / CLI"| BRAIN["Pluggable Brain (agy / claude / openai)"]
    API -->|"Allowlisted HTTPS"| DOCS["Official Docs Reader"]
    API -->|"Hardened Containers"| DOCKER["Docker Sandbox (--cap-drop ALL)"]
    API --> DB["SQLite (data/app.db)"]
```

- **Local Audio Pipeline:** Speech-to-text (`faster-whisper`), text-to-speech (`kokoro==0.9.4`), and phoneme alignment (`facebook/wav2vec2-lv-60-espeak-cv-ft`) run locally on CUDA with automatic CPU fallback. Audio never leaves your machine.
- **Pluggable AI Providers:** Switch between **Antigravity (`agy` CLI)**, **Claude Code (`claude` CLI)**, and any **OpenAI-compatible HTTP endpoint** (`httpx` with `follow_redirects=False`, `trust_env=False`, and sandboxed `WorkspaceTools`: `Read`, `Glob`, `Grep`, `Write`, `Edit` — never shell or web tools).
- **Loopback & Cookie Isolation:** When key enforcement is active, the server binds strictly to IPv6 loopback (`::1`), restricts `Host` headers via `TrustedHostMiddleware`, checks `Origin` headers on mutating requests/WebSockets, and scopes the `coach_key` cookie to `coach.localhost` so student class apps on `localhost:<port>` cannot access Mentora AI APIs.
- **Container & Workspace Hardening:** Class containers run non-root with `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 512`, `--memory 2g`, zero host environment variables, and `--internal` networking during preparation. Path traversal, symlinks, and Windows junctions are blocked across workspaces and character packs.
- **Fail-Closed Docs Reader:** Fetches only allowlisted official documentation domains over HTTPS (`trust_env=False`, max 3 checked redirects, 3 MB cap) and sanitizes HTML before passing content to agents as untrusted data.

## Try It in 60 Seconds (Demo Mode)

No GPU, no API key, no LLM CLI, and no Docker required. The demo server wires fake STT, TTS, AI responses, and fake Docker into the real FastAPI app and web UI:

```powershell
.\.venv\Scripts\python.exe scripts/demo_server.py
```

If you are using a system Python environment with dependencies installed, `python scripts/demo_server.py` works as well. Then open:

- `http://127.0.0.1:8001`

Demo state is stored in `data/demo/` (or pass `--data-dir <path>` and `--port <port>`).

## System Requirements

Hardware needs depend on whether you run Demo Mode, CPU-only local voice, GPU-accelerated voice, Docker programming classes, or a local LLM.

| Component | Demo Mode (`scripts/demo_server.py`) | Minimum (CPU Voice + Cloud/CLI AI) | Recommended (GPU Voice + Docker Classes) |
|---|---|---|---|
| **CPU** | 2+ cores (x86_64 or ARM64) | 4+ cores (modern x86_64 or ARM64) | 6+ cores (faster Docker builds and parallel analysis) |
| **RAM** | 4 GB | 8 GB (16 GB when using Docker Desktop) | 16 GB (32 GB if also running a local LLM) |
| **GPU / VRAM** | Integrated graphics (WebGL2 for the 3D avatar; degrades cleanly without WebGL) | Integrated graphics (WebGL2 for the 3D avatar; voice models fall back to CPU automatically) | NVIDIA CUDA GPU with **6 GB+ VRAM** (**8 GB+** recommended) for default local voice |
| **Disk Space** | ~1 GB (Python venv) | ~6 GB free (CPU PyTorch + local audio model cache) | ~10 GB free (CUDA PyTorch + models); **20 GB+** with Docker Desktop class images |
| **Audio** | Speakers or headphones | Microphone + speakers or headphones | Microphone + headphones (avoids echo during voice turns) |

**Workload Notes:**
- **Default Local Audio Stack (`~4-4.5 GB VRAM` active):** On CUDA, Mentora AI loads `faster-whisper` (`large-v3-turbo`, `float16`), `facebook/wav2vec2-lv-60-espeak-cv-ft` (`float16`, 15 s chunks, ~812 MiB peak), and `kokoro==0.9.4` locally. With OS and browser WebGL2 overhead, **6 GB VRAM** is the practical floor for defaults and **8 GB+ VRAM** is comfortable.
- **Lower-Spec / CPU-Only Tuning:** On machines without an NVIDIA GPU (or with 4 GB VRAM), set `COACH_WHISPER_DEVICE=cpu`, `COACH_PHONEME_DEVICE=cpu`, and optionally a lighter Whisper model such as `COACH_WHISPER_MODEL=small` or `base` in `.env` to reduce memory use and CPU transcription latency.
- **3D Companion Avatar:** Rendered in the browser with Three.js (`WebGLRenderer`, capped at 1.5x pixel ratio and paused automatically when the tab is hidden). No dedicated GPU is required for the avatar; if WebGL is unavailable, the avatar hides and all other features still work.
- **Hands-On Programming Classes (Docker):** Each class container is capped at `2 GB` RAM (`--memory 2g`), plus optional service containers (PostgreSQL, Redis, local AWS emulator) and Docker Desktop / WSL2 overhead — **16 GB system RAM** is recommended for programming classes.
- **AI Brain Provider:** Cloud APIs and CLIs (`agy`, `claude`, OpenAI, OpenRouter) add minimal local CPU/GPU load. Running a local 7B-8B model via Ollama or LM Studio simultaneously with GPU voice typically requires **12-16 GB VRAM** total (or offloading voice or LLM layers to CPU with **16-32 GB RAM**).

## Full Local Setup

### Prerequisites
- **OS:** Windows 11 is the primary supported environment for Docker and terminal programming classes (core FastAPI, voice loop, and frontend run cross-platform).
- **Python:** Python 3.12 (`py -3.12`).
- **Audio Tools:** [`ffmpeg`](https://ffmpeg.org/) on `PATH` and [`espeak-ng`](https://github.com/espeak-ng/espeak-ng) (default Windows install path: `C:\Program Files\eSpeak NG`).
- **Optional GPU:** CUDA-capable NVIDIA GPU for fast local Whisper, Kokoro, and wav2vec2 (CPU fallback is supported via `COACH_WHISPER_DEVICE=cpu` and `COACH_PHONEME_DEVICE=cpu`).
- **Optional Docker:** [Docker Desktop](https://www.docker.com/products/docker-desktop/) (required for hands-on programming classes).
- **Frontend Tests (Optional):** Node.js >= 20.19 (zero npm packages required).

### 1. Create Virtual Environment & Install Dependencies

Install PyTorch first so `pip` does not overwrite CUDA support with a CPU-only wheel:

```powershell
py -3.12 -m venv .venv
# CUDA 12.6 GPU build:
.\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cu126
# Or CPU-only build:
# .\.venv\Scripts\python.exe -m pip install torch --index-url https://download.pytorch.org/whl/cpu
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Configure Your AI Provider (`.env`)

Copy `.env.example` to `.env` (real environment variables always take precedence; `.env` is read without mutating `os.environ` so API keys never leak into CLI subprocesses):

```powershell
Copy-Item .env.example .env
```

Pick one of the ready-to-use provider configurations below:

#### Ollama (Local OpenAI-Compatible)
```dotenv
COACH_BRAIN_PROVIDER=openai
COACH_OPENAI_BASE_URL=http://localhost:11434/v1
COACH_OPENAI_MODEL=llama3.1:8b
```

#### LM Studio (Local OpenAI-Compatible)
```dotenv
COACH_BRAIN_PROVIDER=openai
COACH_OPENAI_BASE_URL=http://localhost:1234/v1
COACH_OPENAI_MODEL=local-model
```

#### OpenAI
```dotenv
COACH_BRAIN_PROVIDER=openai
COACH_OPENAI_BASE_URL=https://api.openai.com/v1
COACH_OPENAI_API_KEY=sk-your-api-key-here
COACH_OPENAI_MODEL=gpt-4.1-mini
```

#### OpenRouter
```dotenv
COACH_BRAIN_PROVIDER=openai
COACH_OPENAI_BASE_URL=https://openrouter.ai/api/v1
COACH_OPENAI_API_KEY=sk-or-your-api-key-here
COACH_OPENAI_MODEL=openai/gpt-4.1-mini
```

#### Antigravity (`agy` CLI)
```dotenv
COACH_BRAIN_PROVIDER=agy
# Optional overrides:
# COACH_AGY_INTERLOCUTOR_MODEL=gemini-4-hydrogen
# COACH_AGY_COACH_MODEL=gemini-4-carbon
# COACH_AGY_TIMEOUT_S=30
```

#### Claude Code (`claude` CLI)
```dotenv
COACH_BRAIN_PROVIDER=claude
# Optional overrides:
# COACH_INTERLOCUTOR_MODEL=claude-haiku-5-5
# COACH_COACH_MODEL=sonnet
# COACH_CLAUDE_TIMEOUT_S=20
```

See [`.env.example`](.env.example) for all available options (`COACH_LEVEL`, `COACH_CHARACTER`, `COACH_WHISPER_DEVICE`, `COACH_PHONEME_DEVICE`, `COACH_CLASSES_DIR`, per-role OpenAI models, and `COACH_OPENAI_MAX_TOOL_ROUNDS`).

### 3. Start the Server

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host ::1 --port 8000
```

On startup, the console prints a one-time bootstrap URL containing your generated local key:

```text
http://coach.localhost:8000/key/<key>
```

Open that URL in your browser to set the `coach_key` cookie on `coach.localhost`.

## Running Tests & Checks

```powershell
# Python unit & integration tests (uses fake Docker/LLM/voice models)
.\.venv\Scripts\python.exe -m pytest

# Frontend JS tests (Node >= 20.19, zero npm dependencies)
node --test tests/js/

# Verify committed web/styles.css matches web/styles/app.css
.\.venv\Scripts\python.exe scripts/tailwind.py check

# Audit tracked public files for privacy terms, host paths, and English docs/comments
.\.venv\Scripts\python.exe scripts/check_privacy.py

# Preview the clean public file list without writing
.\.venv\Scripts\python.exe scripts/export_public.py --dry-run
```

## Contributing, Security & Licensing

- **Contributing:** See [`CONTRIBUTING.md`](CONTRIBUTING.md) for development checks, repository rules, adding languages, and creating character packs.
- **Security:** See [`SECURITY.md`](SECURITY.md) for the local threat model and private vulnerability reporting instructions.
- **License:** Source-Available (Non-Commercial) under [`PolyForm-Noncommercial-1.0.0`](LICENSE). See [`NOTICE`](NOTICE) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for copyright and bundled asset attributions.
