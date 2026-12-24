"""Validation and persistence of the Reviewer's output (phase C1d).

Everything Claude returns is untrusted data: validates JSON, sanitizes links (`https` from an allowed domain) and
spoken text (`speakable`), and enforces the rule in spec §5.6 in code: if any test fails (or tests are missing),
the maximum score is 3 and it never passes (`score_capped = True`, `passed = False`).
"""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass

from app.classes.docs import DocsError, allowed_url
from app.classes.teaching import speakable
from app.coach.feedback import FeedbackParseError, extract_json_object

PASSING_SCORE = 4
FAILING_TESTS_MAX_SCORE = 3
SUMMARY_MAX = 4000
ITEM_MAX = 1000
SPOKEN_SUMMARY_MAX = 600
STRENGTHS_MAX = 10
IMPROVEMENTS_MAX = 15
_SENTENCE_RE = re.compile(r"^(.+?[.!?])(?:\s|\Z)", re.DOTALL)


@dataclass(frozen=True)
class ChecksResult:
    expected: int
    total: int
    passed: int
    failed: int
    failed_suites: int
    all_passed: bool
    error: str | None = None
    output: str = ""

    def to_dict(self) -> dict:
        return {
            "expected": self.expected,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "failed_suites": self.failed_suites,
            "all_passed": self.all_passed,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data: dict) -> ChecksResult:
        return cls(
            expected=int(data["expected"]),
            total=int(data["total"]),
            passed=int(data["passed"]),
            failed=int(data["failed"]),
            failed_suites=int(data["failed_suites"]),
            all_passed=bool(data["all_passed"]),
            error=data.get("error"),
        )


@dataclass(frozen=True)
class Improvement:
    file: str
    lines: str | None
    change: str
    why: str
    doc_url: str | None

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "lines": self.lines,
            "change": self.change,
            "why": self.why,
            "doc_url": self.doc_url,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Improvement:
        return cls(
            file=str(data["file"]),
            lines=data.get("lines"),
            change=str(data["change"]),
            why=str(data["why"]),
            doc_url=data.get("doc_url"),
        )


@dataclass(frozen=True)
class TechniqueFeedback:
    appropriate: bool
    note: str
    better: str | None

    def to_dict(self) -> dict:
        return {"appropriate": self.appropriate, "note": self.note, "better": self.better}

    @classmethod
    def from_dict(cls, data: dict) -> TechniqueFeedback:
        return cls(
            appropriate=bool(data["appropriate"]),
            note=str(data["note"]),
            better=data.get("better"),
        )


@dataclass(frozen=True)
class ClassReview:
    score: int
    score_capped: bool
    passed: bool
    checks: ChecksResult
    summary: str
    strengths: tuple[str, ...]
    improvements: tuple[Improvement, ...]
    technique: TechniqueFeedback
    next_step: str
    spoken_summary: str

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "score_capped": self.score_capped,
            "passed": self.passed,
            "checks": self.checks.to_dict(),
            "summary": self.summary,
            "strengths": list(self.strengths),
            "improvements": [item.to_dict() for item in self.improvements],
            "technique": self.technique.to_dict(),
            "next_step": self.next_step,
            "spoken_summary": self.spoken_summary,
        }

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False)

    @classmethod
    def from_json(cls, raw: str) -> ClassReview:
        try:
            data = json.loads(raw)
            return cls(
                score=int(data["score"]),
                score_capped=bool(data["score_capped"]),
                passed=bool(data["passed"]),
                checks=ChecksResult.from_dict(data["checks"]),
                summary=str(data["summary"]),
                strengths=tuple(str(item) for item in data["strengths"]),
                improvements=tuple(Improvement.from_dict(item) for item in data["improvements"]),
                technique=TechniqueFeedback.from_dict(data["technique"]),
                next_step=str(data["next_step"]),
                spoken_summary=str(data["spoken_summary"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Stored class review is not valid: {exc}") from exc


def _require_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()[:limit]


def _optional_lines(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, str):
        text = value.strip()[:80]
        return text or None
    raise ValueError("improvement.lines must be a string, integer, or null.")


def _safe_doc_url(value: object, allowed_domains: Sequence[str]) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return allowed_url(value.strip(), allowed_domains)
    except (DocsError, ValueError):
        return None


def _parse_improvement(raw: object, index: int, allowed_domains: Sequence[str]) -> Improvement:
    if not isinstance(raw, dict):
        raise ValueError(f"improvements[{index}] must be an object.")
    return Improvement(
        file=_require_text(raw.get("file"), f"improvements[{index}].file", 300),
        lines=_optional_lines(raw.get("lines")),
        change=_require_text(raw.get("change"), f"improvements[{index}].change", ITEM_MAX),
        why=_require_text(raw.get("why"), f"improvements[{index}].why", ITEM_MAX),
        doc_url=_safe_doc_url(raw.get("doc_url"), allowed_domains),
    )


def _fallback_spoken(summary: str) -> str:
    clean = speakable(summary)
    match = _SENTENCE_RE.match(clean)
    sentence = match.group(1).strip() if match else clean
    return sentence[:SPOKEN_SUMMARY_MAX] or "Evaluation complete."


def parse_review(reply: str, checks: ChecksResult, allowed_domains: Sequence[str]) -> ClassReview:
    """Read and validate the Reviewer's response. Ignores the model's `checks` and caps score at 3 if tests fail."""
    try:
        data = extract_json_object(reply)
    except FeedbackParseError as exc:
        raise ValueError(str(exc)) from exc

    raw_score = data.get("score")
    if isinstance(raw_score, bool) or not isinstance(raw_score, int) or not 1 <= raw_score <= 5:
        raise ValueError("score must be an integer from 1 to 5.")

    summary = _require_text(data.get("summary"), "summary", SUMMARY_MAX)

    raw_strengths = data.get("strengths")
    if not isinstance(raw_strengths, list):
        raise ValueError("strengths must be a list of strings.")
    strengths = tuple(
        item.strip()[:ITEM_MAX]
        for item in raw_strengths[:STRENGTHS_MAX]
        if isinstance(item, str) and item.strip()
    )

    raw_improvements = data.get("improvements")
    if not isinstance(raw_improvements, list):
        raise ValueError("improvements must be a list.")
    improvements = tuple(
        _parse_improvement(item, i, allowed_domains)
        for i, item in enumerate(raw_improvements[:IMPROVEMENTS_MAX])
    )

    raw_technique = data.get("technique")
    if not isinstance(raw_technique, dict):
        raise ValueError("technique must be an object.")
    appropriate = raw_technique.get("appropriate")
    if not isinstance(appropriate, bool):
        raise ValueError("technique.appropriate must be a boolean.")
    note = _require_text(raw_technique.get("note"), "technique.note", ITEM_MAX)
    raw_better = raw_technique.get("better")
    better = raw_better.strip()[:ITEM_MAX] if isinstance(raw_better, str) and raw_better.strip() else None
    technique = TechniqueFeedback(appropriate=appropriate, note=note, better=better)

    next_step = _require_text(data.get("next_step"), "next_step", ITEM_MAX)

    raw_spoken = data.get("spoken_summary")
    cleaned_spoken = speakable(raw_spoken).strip()[:SPOKEN_SUMMARY_MAX] if isinstance(raw_spoken, str) else ""
    spoken_summary = cleaned_spoken or _fallback_spoken(summary)

    score_capped = not checks.all_passed and raw_score > FAILING_TESTS_MAX_SCORE
    score = FAILING_TESTS_MAX_SCORE if score_capped else raw_score
    passed = bool(checks.all_passed and score >= PASSING_SCORE)

    return ClassReview(
        score=score,
        score_capped=score_capped,
        passed=passed,
        checks=checks,
        summary=summary,
        strengths=strengths,
        improvements=improvements,
        technique=technique,
        next_step=next_step,
        spoken_summary=spoken_summary,
    )


def review_fix_message(error: str) -> str:
    return (
        f"Your review output was invalid ({error}). Return ONLY a valid JSON object matching the exact schema "
        'with integer score (1-5), summary, strengths, improvements, technique, next_step, and spoken_summary.'
    )
