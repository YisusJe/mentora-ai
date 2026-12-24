"""Class content (`.coach/class.json`) and the Preparer's final line.

Everything Claude writes is untrusted data: nothing here raises on bad input; any issues are returned in English
to Claude in the fix message.
"""
from __future__ import annotations

import json
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.classes.docs import DocsError, allowed_url, normalize_url
from app.coach.technologies import PACKAGE_RE, clean_domain
from app.store.courses import PendingPackage

SECTIONS = {"new": (3, 7), "review": (2, 3)}
TITLE_MAX = 120
SPOKEN_INTRO_MAX = 600
BODY_MAX = 20_000
NARRATION_MAX = 40  # paragraphs
PARAGRAPH_MAX = 1500
SOURCES_MAX = 6
TRY_IT_MAX = 1000
BRIEF_MAX = 4000
REQUIREMENTS_MAX = 10
REQUIREMENT_MAX = 500  # the prompt asks for <= 300; code allows margin up to 500
SPOKEN_BRIEF_MAX = 1500
WHY_MAX = 300
REASON_MAX = 300
SPOKEN_FORBIDDEN = "`{}<>@"
CONTENT_FILE = Path(".coach") / "class.json"
MAX_PROBLEMS = 20
ECHO_MAX = 80  # maximum snippet of Claude's own value echoed back in a problem message


@dataclass(frozen=True)
class Source:
    title: str
    url: str


@dataclass(frozen=True)
class Section:
    title: str
    spoken_intro: str
    body: str
    narration: tuple[str, ...]
    sources: tuple[Source, ...]
    try_it: str | None


@dataclass(frozen=True)
class Activity:
    title: str
    brief: str
    requirements: tuple[str, ...]
    spoken_brief: str


@dataclass(frozen=True)
class ClassContent:
    sections: tuple[Section, ...]
    activity: Activity
    services: tuple[str, ...]

    def to_json(self) -> str:
        return json.dumps({
            "sections": [{"title": s.title, "spoken_intro": s.spoken_intro, "body": s.body,
                          "narration": list(s.narration), "sources": [{"title": x.title, "url": x.url}
                                                                      for x in s.sources], "try_it": s.try_it}
                         for s in self.sections],
            "activity": {"title": self.activity.title, "brief": self.activity.brief,
                         "requirements": list(self.activity.requirements), "spoken_brief": self.activity.spoken_brief},
            "services": list(self.services)}, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str) -> "ClassContent":
        """Read what `to_json` wrote (already validated on save). Raises ValueError on invalid format."""
        try:
            data = json.loads(text)
            sections = tuple(
                Section(s["title"], s["spoken_intro"], s["body"], tuple(s["narration"]),
                        tuple(Source(x["title"], x["url"]) for x in s["sources"]), s["try_it"])
                for s in data["sections"])
            a = data["activity"]
            activity = Activity(a["title"], a["brief"], tuple(a["requirements"]), a["spoken_brief"])
            return cls(sections, activity, tuple(data["services"]))
        except (KeyError, TypeError, ValueError) as error:
            raise ValueError(f"Stored class content is not valid: {error}") from error


def _text(value: object, field: str, limit: int, problems: list[str]) -> str:
    """Require a non-empty string within `limit`; otherwise append a problem and return `""`."""
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{field} must be a non-empty string.")
        return ""
    if len(value) > limit:
        problems.append(f"{field} is too long ({len(value)} characters, at most {limit}).")
    return value


def _spoken(value: str, field: str, problems: list[str]) -> None:
    """What the instructor says aloud: no symbols or code."""
    bad = sorted({c for c in value if c in SPOKEN_FORBIDDEN})
    if bad:
        problems.append(f"{field} is read aloud, so it cannot contain {' '.join(bad)} (write symbols and code as "
                        "words).")


def _list(value: object, field: str, low: int, high: int, problems: list[str]) -> list:
    if not isinstance(value, list) or not low <= len(value) <= high:
        problems.append(f"{field} must be a list of {low} to {high} items.")
        return []
    return value


def _source(raw: object, field: str, domains: Sequence[str], read: set[str], problems: list[str]) -> Source | None:
    if not isinstance(raw, dict):
        problems.append(f"{field} must be an object with title and url.")
        return None
    title = _text(raw.get("title"), f"{field}.title", TITLE_MAX, problems)
    url = raw.get("url")
    if not isinstance(url, str):
        problems.append(f"{field}.url must be a string.")
        return None
    try:
        clean = allowed_url(url, domains)
    except (DocsError, ValueError) as error:
        problems.append(f"{field}.url is not an allowed documentation page ({str(error)[:ECHO_MAX]}).")
        return None
    if normalize_url(clean) not in read:
        problems.append(f"{field}.url was not read in this session with read_doc: {clean[:ECHO_MAX]}")
        return None
    return Source(title, clean)


def _section(raw: object, n: int, domains: Sequence[str], read: set[str], problems: list[str]) -> Section | None:
    f = f"sections[{n}]"
    if not isinstance(raw, dict):
        problems.append(f"{f} must be an object.")
        return None
    title = _text(raw.get("title"), f"{f}.title", TITLE_MAX, problems)
    intro = _text(raw.get("spoken_intro"), f"{f}.spoken_intro", SPOKEN_INTRO_MAX, problems)
    _spoken(intro, f"{f}.spoken_intro", problems)
    body = _text(raw.get("body"), f"{f}.body", BODY_MAX, problems)
    narration = []
    for i, p in enumerate(_list(raw.get("narration"), f"{f}.narration", 1, NARRATION_MAX, problems)):
        paragraph = _text(p, f"{f}.narration[{i}]", PARAGRAPH_MAX, problems)
        _spoken(paragraph, f"{f}.narration[{i}]", problems)
        narration.append(paragraph)
    sources = [_source(s, f"{f}.sources[{i}]", domains, read, problems)
               for i, s in enumerate(_list(raw.get("sources"), f"{f}.sources", 1, SOURCES_MAX, problems))]
    try_it = raw.get("try_it")
    if try_it is not None:
        try_it = _text(try_it, f"{f}.try_it (text or null)", TRY_IT_MAX, problems)
    return Section(title, intro, body, tuple(narration), tuple(s for s in sources if s), try_it)


def _activity(raw: object, problems: list[str]) -> Activity | None:
    if not isinstance(raw, dict):
        problems.append("activity must be an object.")
        return None
    title = _text(raw.get("title"), "activity.title", TITLE_MAX, problems)
    brief = _text(raw.get("brief"), "activity.brief", BRIEF_MAX, problems)
    requirements = tuple(_text(r, f"activity.requirements[{i}]", REQUIREMENT_MAX, problems) for i, r in enumerate(
        _list(raw.get("requirements"), "activity.requirements", 1, REQUIREMENTS_MAX, problems)))
    spoken = _text(raw.get("spoken_brief"), "activity.spoken_brief", SPOKEN_BRIEF_MAX, problems)
    _spoken(spoken, "activity.spoken_brief", problems)
    return Activity(title, brief, requirements, spoken)


def read_content(path: Path, *, kind: str, services: Collection[str], domains: Sequence[str],
                 read: Collection[str]) -> tuple[ClassContent | None, list[str]]:
    """Read and validate `.coach/class.json` inside project folder `path`. Returns the content and no problems,
    or `None` and the problems in English. Never raises."""
    file = Path(path) / CONTENT_FILE
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, [f"{CONTENT_FILE.as_posix()} does not exist: write it."]
    except (OSError, ValueError) as error:
        return None, [f"{CONTENT_FILE.as_posix()} cannot be read as UTF-8 JSON ({str(error)[:ECHO_MAX]})."]
    if not isinstance(data, dict):
        return None, [f"{CONTENT_FILE.as_posix()} must be a JSON object."]
    problems: list[str] = []
    low, high = SECTIONS.get(kind, SECTIONS["new"])
    read_set = {normalize_url(u) for u in read}
    sections = [_section(s, i, domains, read_set, problems)
                for i, s in enumerate(_list(data.get("sections"), "sections", low, high, problems))]
    activity = _activity(data.get("activity"), problems)
    raw_services = data.get("services")
    chosen: list[str] = []
    if not isinstance(raw_services, list):
        problems.append("services must be a list (empty if the project uses none).")
    else:
        for s in raw_services:
            if isinstance(s, str) and s in services:
                chosen.append(s)
            else:
                problems.append(f"services contains {repr(s)[:ECHO_MAX]}, which is not one of the class's services "
                                f"({', '.join(sorted(services)) or 'none'}).")
    if problems or activity is None or None in sections:
        return None, problems[:MAX_PROBLEMS] or ["The class content is not valid."]
    return ClassContent(tuple(sections), activity, tuple(chosen)), []


@dataclass(frozen=True)
class Outcome:
    kind: str  # "done", "blocked", "needs_package", or "invalid"
    reason: str = ""
    package: PendingPackage | None = None


def parse_outcome(reply: str, *, approved: Collection[str], denied: Collection[str]) -> Outcome:
    """The last non-empty line of the Preparer's final message."""
    lines = [line.strip() for line in str(reply).splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    if last == "DONE":
        return Outcome("done")
    if last.startswith("BLOCKED:"):
        reason = last[len("BLOCKED:"):].strip()[:REASON_MAX]
        if not reason:
            return Outcome("invalid", "BLOCKED must be followed by the reason, for example BLOCKED: <reason>.")
        return Outcome("blocked", reason)
    if last.startswith("NEEDS_PACKAGE:"):
        return _needs_package(last[len("NEEDS_PACKAGE:"):], approved, denied)
    return Outcome("invalid", "The last line must be exactly DONE, BLOCKED: <reason> or NEEDS_PACKAGE: {...}.")


def _needs_package(raw: str, approved: Collection[str], denied: Collection[str]) -> Outcome:
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return Outcome("invalid", "NEEDS_PACKAGE must be followed by a JSON object with name, why and docs.")
    name, why, docs = data.get("name"), data.get("why"), data.get("docs")
    if not isinstance(name, str) or not PACKAGE_RE.match(name):
        return Outcome("invalid", "NEEDS_PACKAGE name must be a bare npm package name, with no version.")
    if name in approved:
        return Outcome("invalid", f"{name} is already approved: install it with the install tool.")
    if name in denied:
        return Outcome("invalid", f"{name} was refused by the student: work without it.")
    if not isinstance(why, str) or not 1 <= len(why.strip()) <= WHY_MAX:
        return Outcome("invalid", f"NEEDS_PACKAGE why must be 1 to {WHY_MAX} characters.")
    if docs is not None:
        try:
            docs = clean_domain(docs)
        except ValueError as error:
            return Outcome("invalid", f"NEEDS_PACKAGE docs must be null or a clean documentation domain ({str(error)[:ECHO_MAX]}).")
    return Outcome("needs_package", package=PendingPackage(name, why.strip(), docs))
