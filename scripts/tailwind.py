"""Tailwind CSS for the web front end, through Tailwind's standalone binary (no Node, no npm, no package.json).

The source is web/styles/app.css (the colour tokens, the theme and the rules of the components). The output,
web/styles.css, is committed, so running the app never needs this script: only whoever changes the styles, or
the classes used in web/index.html and the own .js files of web/, runs it, and commits web/styles.css with the
change.

Usage (from the repo root, or from anywhere with the script's path):
    python scripts/tailwind.py install   download the pinned binary into .tools/ and verify its SHA-256
    python scripts/tailwind.py build     compile web/styles/app.css into web/styles.css (minified)
    python scripts/tailwind.py watch     rebuild web/styles.css on every change, until Ctrl+C
    python scripts/tailwind.py check     exit 1 if web/styles.css is not what build would write (for CI)

build, watch and check install the binary first when it is missing. The binary lives in .tools/ (ignored by git),
in a folder named after its version. To move to another Tailwind version, change VERSION and copy the hashes of
the assets below from that release's sha256sums.txt.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "4.3.5"

# Release asset of the standalone binary for each (platform.system(), platform.machine()).
ASSETS = {
    ("Windows", "AMD64"): "tailwindcss-windows-x64.exe",
    ("Linux", "x86_64"): "tailwindcss-linux-x64",
    ("Linux", "aarch64"): "tailwindcss-linux-arm64",
    ("Darwin", "arm64"): "tailwindcss-macos-arm64",
    ("Darwin", "x86_64"): "tailwindcss-macos-x64",
}

# From sha256sums.txt of release v4.3.5 of tailwindlabs/tailwindcss.
SHA256 = {
    "tailwindcss-windows-x64.exe": "2803583268c53f4713e89943e211081fddb186c0a4a7d07b5c342c6ae853ec95",
    "tailwindcss-linux-x64": "e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc",
    "tailwindcss-linux-arm64": "ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad",
    "tailwindcss-macos-arm64": "f3f4f5d1727e2b693b8f1c9a1492b5dd87008c86ea286bee1589cb458e6235fc",
    "tailwindcss-macos-x64": "a63702686a3ed048b3135d84a73be49ea9d47f880c9b20e54b3ef60934ad8cdf",
}

RELEASE_URL = f"https://github.com/tailwindlabs/tailwindcss/releases/download/v{VERSION}/"
ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = ROOT / ".tools" / f"tailwindcss-{VERSION}"
SOURCE = "web/styles/app.css"  # relative to ROOT, where the binary runs
OUTPUT = Path("web/styles.css")
DOWNLOAD_TIMEOUT_S = 60


def asset_name(system: str, machine: str) -> str:
    """The release asset for a platform, as `platform.system()` and `platform.machine()` name it."""
    try:
        return ASSETS[(system, machine)]
    except KeyError:
        supported = ", ".join(f"{s} {m}" for s, m in ASSETS)
        raise SystemExit(f"No Tailwind {VERSION} standalone binary for {system} {machine} "
                         f"(supported: {supported}).") from None


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path, expected: str) -> None:
    """Stop, deleting the file, when its SHA-256 is not the expected one."""
    actual = sha256_of(path)
    if actual != expected:
        path.unlink()
        raise SystemExit(f"{path}: SHA-256 {actual} is not the pinned {expected}; the file was deleted.")


def build_command(binary: Path, output: Path) -> list[str]:
    """The binary's command line to compile the source into `output`; it runs with ROOT as working directory."""
    return [str(binary), "-i", SOURCE, "-o", str(output), "--minify"]


def binary_path() -> Path:
    return TOOLS_DIR / asset_name(platform.system(), platform.machine())


def download(binary: Path) -> None:
    """Download the release asset to `binary`, which only appears once its hash is verified."""
    url = RELEASE_URL + binary.name
    binary.parent.mkdir(parents=True, exist_ok=True)
    partial = binary.with_name(binary.name + ".part")
    print(f"Downloading {url}", file=sys.stderr)
    try:
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_S) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
    except OSError as error:  # URLError and HTTPError included
        partial.unlink(missing_ok=True)
        raise SystemExit(f"Could not download {url}: {error}") from None
    verify(partial, SHA256[binary.name])
    if os.name != "nt":
        partial.chmod(partial.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    partial.replace(binary)


def ensure_binary(verify_existing: bool = False) -> Path:
    """The binary for this platform, downloaded first when it is missing."""
    binary = binary_path()
    if not binary.exists():
        download(binary)
    elif verify_existing:
        verify(binary, SHA256[binary.name])
    return binary


def run(command: list[str]) -> None:
    result = subprocess.run(command, cwd=ROOT)
    if result.returncode:
        raise SystemExit(result.returncode)


def install() -> int:
    print(f"Tailwind {VERSION}: {ensure_binary(verify_existing=True)}")
    return 0


def build() -> int:
    run(build_command(ensure_binary(), OUTPUT))
    return 0


def watch() -> int:
    try:
        run(build_command(ensure_binary(), OUTPUT) + ["--watch"])
    except KeyboardInterrupt:
        pass
    return 0


def check() -> int:
    """0 when web/styles.css is exactly what build would write; 1, saying how to fix it, otherwise."""
    binary = ensure_binary()
    handle, name = tempfile.mkstemp(suffix=".css")
    os.close(handle)
    fresh = Path(name)
    try:
        run(build_command(binary, fresh))
        committed = ROOT / OUTPUT
        if not committed.exists() or committed.read_bytes() != fresh.read_bytes():
            print(f"{OUTPUT.as_posix()} is out of date: run scripts/tailwind.py build", file=sys.stderr)
            return 1
    finally:
        fresh.unlink(missing_ok=True)
    print(f"{OUTPUT.as_posix()} is up to date.")
    return 0


COMMANDS = {"install": install, "build": build, "watch": watch, "check": check}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Tailwind {VERSION} for web/, through its standalone binary.")
    parser.add_argument("command", choices=COMMANDS, help="install, build, watch or check")
    return COMMANDS[parser.parse_args(argv).command]()


if __name__ == "__main__":
    sys.exit(main())
