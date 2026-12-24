"""Demo server: the real app with fake speech-to-text, voice and brain, so the UI can be seen without a GPU or Claude.

Usage (from the repo root):
    python scripts/demo_server.py [--port 8001] [--data-dir data/demo]

Data goes to data/demo/ (ignored by git), or to the folder given with --data-dir. Maya Brooks and her bundled CC0
VRM avatar appear out of the box without copying anything to <data-dir>/avatar/. «Open in VS Code» and «Open the
terminal» of a ready class open nothing here: the demo only logs what they would open.
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import FastAPI  # noqa: E402

from app import prepare_api  # noqa: E402
from app.brain.switchable import PROVIDER_LABELS, ProviderSpec, SwitchableBrain, resolve_initial_provider  # noqa: E402
from app.config import VALID_BRAIN_PROVIDERS  # noqa: E402
from app.main import create_app  # noqa: E402
from tests.helpers import make_services  # noqa: E402

DEMO_DIR = ROOT / "data" / "demo"
log = logging.getLogger("demo_server")


def demo_open_vscode(folder: Path, cwd: Path) -> None:
    """The demo's «Open in VS Code»: it only logs the folder (it never starts VS Code on this PC)."""
    log.info("Demo: VS Code would open %s (nothing is opened).", folder)


def demo_open_terminal(launcher: Path) -> None:
    """The demo's «Open the terminal»: it only logs the launcher (it never opens a console on this PC)."""
    log.info("Demo: the class terminal would open with %s (nothing is opened).", launcher)


def demo_services(data_dir: Path):
    """Build fake services with a switchable brain over FakeBrain respecting the stored provider."""
    services = make_services(data_dir)
    initial = resolve_initial_provider(
        services.store.get_brain_provider(),
        services.settings.brain_provider,
        services.settings.brain_provider_explicit,
        {provider: True for provider in VALID_BRAIN_PROVIDERS},
    )
    fake_brain = services.brain
    services.brain = SwitchableBrain(
        [
            ProviderSpec(
                id=provider,
                label=PROVIDER_LABELS[provider],
                brain=fake_brain,
                is_available=lambda: True,
            )
            for provider in VALID_BRAIN_PROVIDERS
        ],
        initial=initial,
    )
    return services


def build_app(data_dir: Path) -> FastAPI:
    """The production app (production allowed hosts) with fake services whose data lives in `data_dir`.

    It starts without the API key (`require_key=False`): everything here is fake (no Claude, no models, none of the
    user's data) and its Docker is the fake one, so a class container that reaches it spends and reads nothing. The
    endpoints that open VS Code or the class terminal only log what they would open: the demo opens no window."""
    prepare_api.open_vscode = demo_open_vscode
    prepare_api.open_terminal = demo_open_terminal
    data_dir.mkdir(parents=True, exist_ok=True)
    return create_app(lambda: demo_services(data_dir), require_key=False)


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(
        description="Serve the app with fake models (no GPU, no Claude). Data is kept in data/demo/ (or --data-dir). "
                    "Maya Brooks and her bundled CC0 VRM avatar appear out of the box without copying anything to <data-dir>/avatar/. "
                    "It runs without the API key: everything is fake, so nothing real is exposed.")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--data-dir", type=Path, default=DEMO_DIR,
                        help="where the demo keeps its data (default: data/demo/)")
    args = parser.parse_args(argv)
    uvicorn.run(build_app(args.data_dir), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
