import json

import pytest

from app.classes.review import (
    FAILING_TESTS_MAX_SCORE,
    PASSING_SCORE,
    ChecksResult,
    ClassReview,
    Improvement,
    TechniqueFeedback,
    parse_review,
    review_fix_message,
)


def make_checks(*, all_passed: bool = True, passed: int = 5, total: int = 5) -> ChecksResult:
    return ChecksResult(
        expected=total,
        total=total,
        passed=passed,
        failed=total - passed,
        failed_suites=0,
        all_passed=all_passed,
        error=None if all_passed else "1 test failed",
        output="vitest output",
    )


def sample_payload(**overrides) -> dict:
    base = {
        "score": 4,
        "summary": "Clean exception filter and proper HTTP status codes.",
        "strengths": ["Uses Built-in NotFoundException cleanly."],
        "improvements": [
            {
                "file": "src/books/books.controller.ts",
                "lines": "12-18",
                "change": "Use ParseIntPipe on the route param.",
                "why": "Avoids manual Number() checks in every handler.",
                "doc_url": "https://docs.nestjs.com/pipes",
            }
        ],
        "technique": {
            "appropriate": True,
            "note": "HTTP exceptions and an exception filter fit the problem well.",
            "better": None,
        },
        "next_step": "Try custom exception filters next.",
        "spoken_summary": "Nice work! You passed all the checks with a score of 4 out of 5.",
    }
    base.update(overrides)
    return base


def test_parse_review_passes_with_score_4_and_ignores_model_checks():
    checks = make_checks(all_passed=True, passed=5, total=5)
    raw = "```json\n" + json.dumps({**sample_payload(score=PASSING_SCORE), "checks": {"passed": 999}}) + "\n```"
    review = parse_review(raw, checks, ("docs.nestjs.com",))
    assert review.score == 4 and review.score_capped is False and review.passed is True
    assert review.checks == checks
    assert review.improvements == (
        Improvement(
            file="src/books/books.controller.ts",
            lines="12-18",
            change="Use ParseIntPipe on the route param.",
            why="Avoids manual Number() checks in every handler.",
            doc_url="https://docs.nestjs.com/pipes",
        ),
    )
    assert review.technique == TechniqueFeedback(True, "HTTP exceptions and an exception filter fit the problem well.", None)


def test_parse_review_caps_score_at_3_when_any_test_fails():
    checks = make_checks(all_passed=False, passed=4, total=5)
    high = parse_review(json.dumps(sample_payload(score=5)), checks, ("docs.nestjs.com",))
    assert high.score == FAILING_TESTS_MAX_SCORE == 3
    assert high.score_capped is True and high.passed is False

    low = parse_review(json.dumps(sample_payload(score=2)), checks, ("docs.nestjs.com",))
    assert low.score == 2 and low.score_capped is False and low.passed is False


def test_parse_review_sanitizes_doc_urls_and_spoken_summary():
    checks = make_checks(all_passed=True)
    payload = sample_payload(
        improvements=[
            {"file": "a.ts", "lines": None, "change": "c", "why": "w", "doc_url": "javascript:alert(1)"},
            {"file": "b.ts", "lines": "5", "change": "c", "why": "w", "doc_url": "https://evil.test/x"},
            {"file": "c.ts", "lines": "9", "change": "c", "why": "w", "doc_url": "http://docs.nestjs.com/guards"},
        ],
        spoken_summary="Great job using `ParseIntPipe`! ```const x = 1;```",
    )
    review = parse_review(json.dumps(payload), checks, ("docs.nestjs.com",))
    assert [imp.doc_url for imp in review.improvements] == [None, None, None]
    assert review.spoken_summary == "Great job using ParseIntPipe!"

    fallback = parse_review(
        json.dumps(sample_payload(spoken_summary="```only code```", summary="First sentence here. Second sentence.")),
        checks,
        ("docs.nestjs.com",),
    )
    assert fallback.spoken_summary == "First sentence here."


@pytest.mark.parametrize("bad", [
    "not json",
    json.dumps(sample_payload(score=True)),
    json.dumps(sample_payload(score=6)),
    json.dumps(sample_payload(score=0)),
    json.dumps(sample_payload(summary="  ")),
    json.dumps(sample_payload(technique={"appropriate": "yes", "note": "x"})),
    json.dumps(sample_payload(next_step="")),
    json.dumps(sample_payload(improvements=[{"file": "", "change": "c", "why": "w"}])),
])
def test_parse_review_rejects_invalid_shapes(bad):
    with pytest.raises(ValueError):
        parse_review(bad, make_checks(), ("docs.nestjs.com",))


def test_class_review_json_round_trip():
    review = parse_review(json.dumps(sample_payload()), make_checks(), ("docs.nestjs.com",))
    restored = ClassReview.from_json(review.to_json())
    assert restored.to_dict() == review.to_dict()
    assert restored.checks.output == ""
    assert "valid JSON" in review_fix_message("missing summary")
