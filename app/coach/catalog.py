"""Editable catalog of pronunciation issues (`catalog.yaml`)."""
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.i18n import localized_text

CATALOG_PATH = Path(__file__).parent / "catalog.yaml"
KINDS = ("omitted_syllable", "ed_ending", "epenthesis")
GENERIC = ("consonant", "vowel")
WHERES = ("final", "initial")


@dataclass(frozen=True)
class Rule:
    expected: tuple[str, ...] | str  # phonemes, or "consonant" / "vowel"
    produced: tuple[str, ...]  # () = omitted
    where: str | None = None  # "final" (after the last vowel) or "initial" (before the first)
    isolated_vowel: bool = False  # does not trigger if the expected vowel is adjacent to another vowel


@dataclass(frozen=True)
class Category:
    id: str
    name: str
    explanation: str
    example: str
    kind: str | None
    rules: tuple[Rule, ...]
    only_in_corrections: bool = False  # only counts when comparing with the word the student said they meant


@dataclass(frozen=True)
class Catalog:
    categories: dict[str, Category]

    def names(self, ids: Iterable[str]) -> list[str]:
        return [self.categories[i].name if i in self.categories else i for i in ids]


def _phones(value: object, where: str, path: Path, *, allow_generic: bool = False) -> tuple[str, ...] | str:
    if allow_generic and value in GENERIC:
        return str(value)
    if isinstance(value, str) and value:
        return (value,)
    if isinstance(value, list) and all(isinstance(p, str) and p for p in value):
        return tuple(value)
    raise ValueError(f"Catalog {path.name}: {where} has invalid phonemes (use a string or list of strings).")


def _rule(entry: object, cat_id: str, path: Path) -> Rule:
    where_txt = f"a rule in '{cat_id}'"
    if not isinstance(entry, dict):
        raise ValueError(f"Catalog {path.name}: {where_txt} must be a mapping.")
    for key in ("expected", "produced"):
        if key not in entry:
            raise ValueError(f"Catalog {path.name}: {where_txt} is missing '{key}'.")
    expected = _phones(entry["expected"], f"'expected' in {where_txt}", path, allow_generic=True)
    produced = _phones(entry["produced"], f"'produced' in {where_txt}", path)
    where = entry.get("where")
    if where is not None and where not in WHERES:
        raise ValueError(f"Catalog {path.name}: {where_txt} has unknown 'where': {where!r}.")
    isolated = entry.get("isolated_vowel", False)
    if not isinstance(isolated, bool):
        raise ValueError(f"Catalog {path.name}: {where_txt} has non-boolean 'isolated_vowel'.")
    return Rule(expected, tuple(produced), where, isolated)


def load_catalog(path: Path = CATALOG_PATH, *, locale: str | None = None) -> Catalog:
    """Read the catalog on every call so the user can edit it without restarting. Raises ValueError if malformed."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Could not read pronunciation catalog ({path}): {exc}") from exc
    except yaml.YAMLError as exc:
        raise ValueError(f"Catalog {path.name} is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("categories"), list):
        raise ValueError(f"Catalog {path.name} must contain a 'categories' list.")
    categories: dict[str, Category] = {}
    for entry in data["categories"]:
        if not isinstance(entry, dict) or not str(entry.get("id") or "").strip():
            raise ValueError(f"Catalog {path.name} has a category without 'id'.")
        cat_id = str(entry["id"])
        if cat_id in categories:
            raise ValueError(f"Catalog {path.name} duplicates category id '{cat_id}'.")
        where = f"{path.name}: category '{cat_id}'"
        name = localized_text(entry.get("name"), locale=locale, field="name", where=where)
        explanation = localized_text(entry.get("explanation"), locale=locale, field="explanation", where=where)
        example = entry.get("example")
        if not isinstance(example, str) or not example.strip():
            raise ValueError(f"{where}: 'example' must be a non-empty string.")
        kind = entry.get("kind")
        if kind is not None and kind not in KINDS:
            raise ValueError(f"{where}: unknown 'kind': {kind!r}.")
        raw_rules = entry.get("rules") or []
        if not isinstance(raw_rules, list):
            raise ValueError(f"{where}: 'rules' must be a list.")
        rules = tuple(_rule(r, cat_id, path) for r in raw_rules)
        only_in_corrections = entry.get("only_in_corrections", False)
        if not isinstance(only_in_corrections, bool):
            raise ValueError(f"{where}: 'only_in_corrections' must be true or false.")
        categories[cat_id] = Category(cat_id, name, explanation, example.strip(), kind, rules, only_in_corrections)
    return Catalog(categories)
