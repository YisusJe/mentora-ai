"""Programming course technologies: the editable file and its validation."""
from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.classes.service_recipes import get_recipe

TECHNOLOGIES_PATH = Path(__file__).parent / "technologies.yaml"
VOCABULARY_MAX = 30
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+\Z")
# Open-publishing sites: never a documentation source (nor their subdomains).
OPEN_PUBLISHING = ("github.com", "githubusercontent.com", "github.io", "gitlab.com", "npmjs.com", "pypi.org",
                   "medium.com", "dev.to", "stackoverflow.com", "reddit.com")
ID_RE = re.compile(r"^[a-z][a-z0-9_]*\Z")
PACKAGE_RE = re.compile(r"^(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*\Z")
PREFIX = "technologies.yaml:"
TEST_RUNNERS = ("vitest",)
APT_RE = re.compile(r"^[a-z0-9][a-z0-9.+-]*\Z")
ENV_KEY_RE = re.compile(r"^[A-Z_][A-Z0-9_]*\Z")
ENV_VALUE_MAX = 200


@dataclass(frozen=True)
class Package:
    name: str
    major: str | None
    docs: str | None


@dataclass(frozen=True)
class Service:
    id: str
    image: str
    port: int
    env: tuple[tuple[str, str], ...]
    recipe: str = ""


@dataclass(frozen=True)
class Technology:
    id: str
    name: str
    docs: tuple[str, ...]
    image: str
    packages: tuple[Package, ...]
    services: tuple[Service, ...]
    builds_on: tuple[str, ...]
    install_command: str
    test_command: str
    vocabulary: tuple[str, ...]
    apt: tuple[str, ...]
    ports: tuple[int, ...]
    env: tuple[tuple[str, str], ...]
    test_runner: str
    dev_command: str = ""

    @property
    def doc_domains(self) -> tuple[str, ...]:
        """Domains the app may read: the technology's own domains followed by its packages', deduplicated."""
        found = list(self.docs)
        for package in self.packages:
            if package.docs and package.docs not in found:
                found.append(package.docs)
        return tuple(found)


def clean_domain(value: object) -> str:
    """A clean, allowed domain, or `ValueError`."""
    if not isinstance(value, str) or not DOMAIN_RE.match(value):
        raise ValueError(f"'{value}' is not a clean domain (lowercase hostname only, without https:// or path).")
    if value.rsplit(".", 1)[-1].isdigit():  # an IP (127.0.0.1): a real domain never ends in a number
        raise ValueError(f"'{value}' is an IP address, not a domain.")
    for blocked in OPEN_PUBLISHING:
        if value == blocked or value.endswith("." + blocked):
            raise ValueError(f"'{value}' belongs to {blocked}, an open-publishing site.")
    return value


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate keys (YAML would silently keep the last one) and unhashable keys such as a
    list or mapping (`? [a]`). Both errors raise `ValueError`."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                repeated = key in seen
            except TypeError:  # an unhashable key: a list or a mapping
                raise ValueError("a key cannot be a list or a mapping.") from None
            if repeated:
                raise ValueError(f"duplicate key '{key}'.")
            seen.add(key)
        return super().construct_mapping(node, deep)


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string.")
    return value.strip()


def _list(value: object, where: str) -> list:
    if not isinstance(value, list):
        raise ValueError(f"{where} must be a list.")
    return value


def _env(raw: object, where: str) -> tuple[tuple[str, str], ...]:
    """Environment variables: uppercase name and single-line string value."""
    if not isinstance(raw, dict):
        raise ValueError(f"{where}: env must be a mapping of NAME: value.")
    pairs = []
    for key, value in raw.items():
        if not isinstance(key, str) or not ENV_KEY_RE.match(key):
            raise ValueError(f"{where}: env '{key}' is not a valid variable name (uppercase letters, digits, and _).")
        if not isinstance(value, str) or len(value) > ENV_VALUE_MAX or any(c in value for c in ("\n", "\r", "\x00")):
            raise ValueError(
                f"{where}: env '{key}' must be a single-line string of at most {ENV_VALUE_MAX} "
                "characters (quote numbers or yes/no values)."
            )
        pairs.append((key, value))
    return tuple(pairs)


def _port(value: object, low: int, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= 65535:
        raise ValueError(f"{where} must be an integer from {low} to 65535.")
    return value


def _package(raw: object, where: str) -> Package:
    if not isinstance(raw, dict):
        raise ValueError(f"{where} entries must include name.")
    name = raw.get("name")
    if not isinstance(name, str) or not PACKAGE_RE.match(name):
        raise ValueError(f"{where}: '{name}' is not a valid package name.")
    major = raw.get("major")
    if major is not None and not (isinstance(major, str) and major.isascii() and major.isdigit()):
        raise ValueError(f"{where}: major for '{name}' must be digits only, quoted as a string.")
    docs = raw.get("docs")
    return Package(name, major, None if docs is None else clean_domain(docs))


def _dev_command(value: object, where: str) -> str:
    """`commands.dev`: a string that `shlex.split` splits into words (just as `render_compose` does) and whose first word,
    the program, is non-empty. Without this, an unclosed quote would surface as a raw shlex error when starting the app
    (or at the end of an already paid-for preparation)."""
    command = _text(value, f"{where}: commands.dev")
    try:
        words = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"{where}: commands.dev cannot be split into words ({exc}).") from None
    if not words or not words[0]:
        raise ValueError(f"{where}: commands.dev must start with a program.")
    return command


def _apt(value: object, where: str) -> str:
    if not isinstance(value, str) or not APT_RE.match(value):
        raise ValueError(f"{where}: '{value}' is not a valid apt package name.")
    return value


def _technology(tech_id: object, raw: object) -> Technology:
    where = f"'{tech_id}'"
    if not isinstance(tech_id, str) or not ID_RE.match(tech_id):
        raise ValueError(f"id {where} is invalid (lowercase letters, digits, and _, starting with a letter).")
    if not isinstance(raw, dict):
        raise ValueError(f"{where} must be a mapping with fields.")
    docs = tuple(clean_domain(d) for d in _list(raw.get("docs"), f"{where}: docs"))
    if not docs:
        raise ValueError(f"{where}: docs requires at least one domain.")
    packages = tuple(_package(p, f"{where}: packages") for p in _list(raw.get("packages", []), f"{where}: packages"))
    if len({p.name for p in packages}) != len(packages):
        raise ValueError(f"{where}: duplicate package.")
    services = []
    shared_network = 0
    for item in _list(raw.get("services", []), f"{where}: services"):
        if not isinstance(item, dict):
            raise ValueError(f"{where}: each service must include id and image (or recipe).")
        service_id = _text(item.get("id"), f"{where}: service id")
        has_image = "image" in item and item.get("image") is not None
        has_recipe = "recipe" in item and item.get("recipe") is not None
        if has_image and has_recipe:
            raise ValueError(f"{where}: service '{service_id}' must specify image or recipe, not both.")
        if not has_image and not has_recipe:
            raise ValueError(f"{where}: service '{service_id}' requires image or recipe.")
        if has_recipe:
            recipe_name = _text(item.get("recipe"), f"{where}: service recipe")
            recipe = get_recipe(recipe_name)
            image = ""
            if recipe.share_network:
                shared_network += 1
        else:
            recipe_name = ""
            image = _text(item.get("image"), f"{where}: service image")
        services.append(Service(service_id, image,
                                _port(item.get("port"), 1, f"{where}: port of service '{service_id}'"),
                                _env(item.get("env", {}), f"{where}: service '{service_id}'"),
                                recipe=recipe_name))
    if shared_network > 1:
        raise ValueError(f"{where}: only one service can use share_network.")
    if len({s.id for s in services}) != len(services):
        raise ValueError(f"{where}: duplicate service.")
    commands = raw.get("commands")
    if not isinstance(commands, dict):
        raise ValueError(f"{where}: commands must include install and test.")
    vocabulary = tuple(_text(w, f"{where}: vocabulary")
                       for w in _list(raw.get("vocabulary", []), f"{where}: vocabulary"))
    if len(vocabulary) > VOCABULARY_MAX:
        raise ValueError(f"{where}: vocabulary accepts at most {VOCABULARY_MAX} words.")
    builds_on = tuple(_text(b, f"{where}: builds_on") for b in _list(raw.get("builds_on", []), f"{where}: builds_on"))
    apt = tuple(_apt(a, where) for a in _list(raw.get("apt", []), f"{where}: apt"))
    ports = tuple(_port(p, 1024, f"{where}: ports value") for p in _list(raw.get("ports", []), f"{where}: ports"))
    if len(set(ports)) != len(ports):
        raise ValueError(f"{where}: duplicate port in ports.")
    test_runner = raw.get("test_runner")
    if test_runner not in TEST_RUNNERS:
        raise ValueError(f"{where}: test_runner must be one of {', '.join(TEST_RUNNERS)}.")
    dev_command = _dev_command(commands["dev"], where) if "dev" in commands else ""
    if shared_network and (ports or dev_command):
        raise ValueError(f"{where}: a service with share_network cannot specify ports or commands.dev.")
    return Technology(
        id=tech_id, name=_text(raw.get("name"), f"{where}: name"), docs=docs,
        image=_text(raw.get("image"), f"{where}: image"), packages=packages, services=tuple(services),
        builds_on=builds_on, install_command=_text(commands.get("install"), f"{where}: commands.install"),
        test_command=_text(commands.get("test"), f"{where}: commands.test"), vocabulary=vocabulary,
        apt=apt, ports=ports, env=_env(raw.get("env", {}), where), test_runner=test_runner,
        dev_command=dev_command)


def load_technologies(path: Path) -> dict[str, Technology]:
    """Technologies from the file, in file order. Any failure raises `ValueError` starting with `technologies.yaml:`."""
    try:
        data = yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)  # noqa: S506 (SafeLoader)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ValueError(f"{PREFIX} could not read ({exc}).") from exc
    except ValueError as exc:  # a duplicate key
        raise ValueError(f"{PREFIX} {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise ValueError(f"{PREFIX} must contain at least one technology.")
    try:
        techs = {tech_id: _technology(tech_id, raw) for tech_id, raw in data.items()}
        for tech in techs.values():
            for base in tech.builds_on:
                if base not in techs or base == tech.id:
                    raise ValueError(f"'{tech.id}': builds_on '{base}' is not another technology in the file.")
    except ValueError as exc:
        raise ValueError(f"{PREFIX} {exc}") from exc
    return techs
