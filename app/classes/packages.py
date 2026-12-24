"""Package rules: only the app runs npm with internet access, and only with approved package names, exact versions at
least MIN_AGE_DAYS days old, no install scripts, only from the official registry, and with an app-generated lockfile.
Problems are written in English because Claude reads them."""
from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from pathlib import Path

from app.classes.box import ClassBox
from app.classes.docker import INTERNET, RunResult
from app.coach.technologies import PACKAGE_RE

REGISTRY = "https://registry.npmjs.org/"
MIN_AGE_DAYS = 14
INSTALL_TIMEOUT_S = 900.0
EXACT_RE = re.compile(r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?\Z")
DEPENDENCY_SECTIONS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")
OTHER_LOCKFILES = ("npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lock", "bun.lockb")
FORBIDDEN_KEYS = ("overrides", "resolutions", "bundleDependencies", "bundledDependencies", "workspaces")
NPM_FLAGS = f"--ignore-scripts --strict-peer-deps --no-audit --no-fund --registry={REGISTRY}"
NPMRC = (f"registry={REGISTRY}\nignore-scripts=true\nsave-exact=true\naudit=false\nfund=false\n"
         f"min-release-age={MIN_AGE_DAYS}\n")
MAX_REPORTED = 10
# Empties `node_modules` (the working volume, where an offline `run` could plant packages and npm's hidden lock).
# Without an app-created lock, npm builds on what is already installed and preserves planted packages.
EMPTY_NODE_MODULES = "mkdir -p node_modules && find node_modules -mindepth 1 -maxdepth 1 -exec rm -rf {} +"


def cutoff(today: date) -> str:
    """ISO date MIN_AGE_DAYS ago: npm will not install anything published after it (`--before`)."""
    return (today - timedelta(days=MIN_AGE_DAYS)).isoformat()


def name_problems(names: Sequence[object], approved: Mapping[str, str | None]) -> list[str]:
    problems = []
    for name in names:
        if not isinstance(name, str) or not PACKAGE_RE.match(name):
            problems.append(f"'{name}' is not a clean package name (no version, URL, alias or path).")
        elif name not in approved:
            problems.append(f"'{name}' is not in the list of approved packages.")
    return problems


def manifest_problems(package_json: object, approved: Mapping[str, str | None]) -> list[str]:
    if not isinstance(package_json, dict):
        return ["package.json is not an object."]
    problems = []
    for section in DEPENDENCY_SECTIONS:
        deps = package_json.get(section) or {}
        if not isinstance(deps, dict):
            problems.append(f"'{section}' is not an object.")
            continue
        for name, version in deps.items():
            if name not in approved:
                problems.append(f"{section}: '{name}' is not in the list of approved packages.")
            elif not isinstance(version, str) or not EXACT_RE.match(version):
                problems.append(f"{section}: '{name}' has '{version}', which is not an exact version.")
            elif approved[name] and not version.startswith(approved[name] + "."):
                problems.append(f"{section}: '{name}' has '{version}' but the list pins major version"
                                f" {approved[name]}.")
    for key in FORBIDDEN_KEYS:
        if key in package_json:
            problems.append(f"package.json cannot have '{key}'.")
    return problems


def _has_integrity(entry: dict) -> bool:
    integrity = entry.get("integrity")
    return isinstance(integrity, str) and integrity.startswith("sha512-") and len(integrity) > len("sha512-")


def lock_problems(lock: object) -> list[str]:
    """A lockfile is only valid if everything it downloads comes from the official registry."""
    if not isinstance(lock, dict):
        return ["package-lock.json is not an object."]
    if lock.get("lockfileVersion") != 3:
        return ["package-lock.json: lockfileVersion must be 3."]
    if "dependencies" in lock:
        return ["package-lock.json: it has a legacy 'dependencies' section."]
    packages = lock.get("packages")
    if not isinstance(packages, dict) or not isinstance(packages.get(""), dict):
        return ["package-lock.json: 'packages' must be an object with a root entry."]
    problems = []
    for path, entry in packages.items():
        if not path:  # project root
            continue
        if not isinstance(entry, dict):
            problems.append(f"package-lock.json: '{path}' is not an object.")
            continue
        # Each entry downloads the exact package and version it claims. The package is its `name` (internal
        # dependencies use legitimate aliases, such as `strip-ansi-cjs` -> `strip-ansi`), or the path-derived name.
        name = entry.get("name") or str(path).split("node_modules/")[-1]
        version, resolved = entry.get("version"), entry.get("resolved")
        expected = f"{REGISTRY}{name}/-/{str(name).split('/')[-1]}-{version}.tgz"
        if entry.get("link") or resolved != expected or not _has_integrity(entry):
            problems.append(f"package-lock.json: '{path}' does not come from the official registry as"
                            f" {name}@{version} ({resolved}).")
    # Direct dependencies cannot alias another package or carry a different version than the manifest.
    root = packages[""]
    for section in DEPENDENCY_SECTIONS:
        deps = root.get(section) or {}
        if not isinstance(deps, dict):
            problems.append(f"package-lock.json: root '{section}' is not an object.")
            continue
        for name, version in deps.items():
            entry = packages.get(f"node_modules/{name}")
            if section in ("optionalDependencies", "peerDependencies") and entry is None:
                continue
            if (not isinstance(entry, dict) or entry.get("name") not in (None, name)
                    or entry.get("version") != version):
                problems.append(f"package-lock.json: '{name}' is not {name}@{version} in the lockfile.")
    return problems


def _manifest(folder: Path, approved: Mapping[str, str | None]) -> tuple[object | None, list[str]]:
    path = folder / "package.json"
    if not path.is_file():
        return None, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return None, [f"package.json cannot be read: {error}"]
    return data, manifest_problems(data, approved)


def _lock_hash(folder: Path) -> str | None:
    lock = folder / "package-lock.json"
    return hashlib.sha256(lock.read_bytes()).hexdigest() if lock.is_file() else None


def _read_lock(folder: Path) -> list[str]:
    try:
        lock = json.loads((folder / "package-lock.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        return [f"package-lock.json cannot be read: {error}"]
    return lock_problems(lock)


def write_npmrc(folder: Path) -> None:
    (folder / ".npmrc").write_text(NPMRC, encoding="utf-8", newline="\n")


def remove_foreign_lockfiles(folder: Path) -> None:
    for other in OTHER_LOCKFILES:  # npm obeys npm-shrinkwrap.json before package-lock.json
        (folder / other).unlink(missing_ok=True)


def lock_is_ours(box: ClassBox) -> bool:
    current = _lock_hash(box.folder)
    try:
        known = box.lock_mark.read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return current is not None and known == current


def _drop_unmarked_lock(box: ClassBox) -> None:
    """Any `package-lock.json` not written by the app (its hash differs from the recorded one) is deleted: it could pin newer versions."""
    if _lock_hash(box.folder) is not None and not lock_is_ours(box):
        (box.folder / "package-lock.json").unlink()


def _refused(problems: Sequence[str]) -> RunResult:
    return RunResult(2, "\n".join(problems[:MAX_REPORTED]), 0.0, refused=True)


def _mark_lock(box: ClassBox, result: RunResult) -> None:
    """Record the app-written lockfile as ours only if everything it downloads is clean."""
    current = _lock_hash(box.folder)
    if result.exit_code != 0 or current is None or _read_lock(box.folder):
        return
    box.lock_mark.parent.mkdir(parents=True, exist_ok=True)
    box.lock_mark.write_text(current, encoding="utf-8")


def install(box: ClassBox, docker, names: Sequence[object], dev: bool, today: date | None = None) -> RunResult:
    approved = box.approved_map()
    problems = name_problems(names, approved)
    if not problems:
        problems = _manifest(box.folder, approved)[1]  # whatever the project already declares would also be installed
    if problems:
        return _refused(problems)
    write_npmrc(box.folder)
    remove_foreign_lockfiles(box.folder)
    _drop_unmarked_lock(box)
    specs = [shlex.quote(f"{name}@{approved[name]}" if approved[name] else name) for name in names]
    command = (f"npm install --save-exact {'--save-dev ' if dev else ''}{NPM_FLAGS}"
               f" --before={cutoff(today or date.today())} {' '.join(specs)}")
    if not lock_is_ours(box):
        # Without an app lock, npm would build the new lock from whatever is in `node_modules`, which a `run` could
        # have planted with its hidden lock: an unapproved package would end up in a lock the app marks as its own.
        # Empty it in the same container, and if that fails, do not install.
        command = f"{EMPTY_NODE_MODULES} && {command}"
    result = docker.run(box.folder, command, image=box.image, network=INTERNET, label=box.label,
                        deps_volume=box.deps_volume, timeout_s=INSTALL_TIMEOUT_S)
    _mark_lock(box, result)
    return result


def sync_lock(box: ClassBox, docker, today: date | None = None) -> RunResult:
    """Regenerate `package-lock.json` from `package.json` under app rules. Needed when the lock is no longer the one
    `install` left (e.g. `npm uninstall`, which runs offline)."""
    manifest, problems = _manifest(box.folder, box.approved_map())
    if manifest is None and not problems:
        problems = ["There is no package.json."]
    if problems:
        return _refused(problems)
    write_npmrc(box.folder)
    remove_foreign_lockfiles(box.folder)
    # Empty node_modules first: if npm rebuilds the lock from what is installed, it leaves entries without `resolved`
    # or keeps planted packages (see `install`). If clearing fails, do not install.
    command = (f"{EMPTY_NODE_MODULES} && "
               f"rm -f package-lock.json && npm install {NPM_FLAGS} --before={cutoff(today or date.today())}")
    result = docker.run(box.folder, command, image=box.image, network=INTERNET, label=box.label,
                        deps_volume=box.deps_volume, timeout_s=INSTALL_TIMEOUT_S)
    if result.exit_code == 0:
        problems = _read_lock(box.folder)
        if problems:
            return RunResult(2, "\n".join(problems[:MAX_REPORTED]), result.seconds, refused=True)
    _mark_lock(box, result)
    return result


def clean_install(folder: Path, docker, *, image: str, deps_volume: str, label: str,
                  approved: Mapping[str, str | None]) -> RunResult:
    """Reinstall from the lockfile (including on a folder copy): instead of the recorded hash, verify everything the
    lockfile downloads comes from the official registry and the manifest only contains approved packages."""
    write_npmrc(folder)
    remove_foreign_lockfiles(folder)  # `npm ci` obeys npm-shrinkwrap.json before package-lock.json
    manifest, problems = _manifest(folder, approved)
    if manifest is None and not problems:
        problems = ["There is no package.json."]
    problems = problems + _read_lock(folder)
    if problems:
        return _refused(problems)
    return docker.run(folder, f"npm ci {NPM_FLAGS}", image=image, network=INTERNET, label=label,
                      deps_volume=deps_volume, timeout_s=INSTALL_TIMEOUT_S)
