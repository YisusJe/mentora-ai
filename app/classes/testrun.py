"""Test report for a class, in the format of its test runner."""
from __future__ import annotations

import json
from dataclasses import dataclass

REPORT_FILE = ".coach-report.json"
VITEST_KEYS = ("numTotalTests", "numPassedTests", "numFailedTests")


@dataclass(frozen=True)
class TestReport:
    __test__ = False  # prevent pytest from collecting this as a test class

    total: int
    passed: int
    failed: int
    failed_suites: int  # test files that failed without any failing test: failed to load or hook failed


def report_command(runner: str) -> str:
    """Command that runs the tests and writes the JSON report (the app's command, not the Preparer's)."""
    if runner == "vitest":
        return f"npx vitest run --reporter=json --outputFile={REPORT_FILE}"
    raise ValueError(f"Unknown test runner: {runner}")


def parse_report(runner: str, text: str) -> TestReport:
    if runner != "vitest":
        raise ValueError(f"Unknown test runner: {runner}")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise ValueError(f"The test report is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("The test report is not an object.")
    values = []
    for key in VITEST_KEYS:
        value = data.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"The test report has no valid {key}.")
        values.append(value)
    return TestReport(*values, _files_failed_outside_tests(data.get("testResults")))


def _files_failed_outside_tests(results: object) -> int:
    """Files that failed outside their tests: those Vitest marks `status: failed` with zero failing tests. This covers
    files that failed to load (broken import, compile error: no `assertionResults`) and files with a failing hook,
    including `beforeAll` inside a `describe` (its tests are skipped and `message` is empty). A file with a failing
    test does not count even though Vitest's `numFailedTestSuites` counts it (per `describe`): measured with Vitest 4
    in the class container on 2026-12-01 (`test_real_vitest_reports_are_read_as_the_checks_need`)."""
    if not isinstance(results, list):
        raise ValueError("The test report has no valid testResults.")
    count = 0
    for item in results:
        if not isinstance(item, dict) or not isinstance(item.get("assertionResults"), list):
            raise ValueError("The test report has a test file without valid assertionResults.")
        tests = item["assertionResults"]
        if not all(isinstance(test, dict) for test in tests):
            raise ValueError("The test report has a test that is not an object.")
        if item.get("status") == "failed" and not any(test.get("status") == "failed" for test in tests):
            count += 1
    return count
