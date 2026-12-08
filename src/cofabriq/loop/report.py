"""Per-test reports: what a test run says about each test, not only its
exit code (0.10).

A repro counts when it fails for the bug. An exit code can't say that: a
test file that doesn't import, or a run that finds no test, exits red
too. A suite with a `report` rule (`[[loop.suites]]`) writes one, and
`red_why` reads it: at least one test failed, every test file loaded,
and not every failure is a missing import (the test reaches for what the
fix would add). The real-issue judge reads the same reports per test
(`eval/real.py`).

Two formats: JUnit XML (pytest `--junitxml`, vitest and Playwright's
`junit` reporter), written to `$COFABRIQ_REPORT`, a file in a folder
outside the worktree mounted for the run; and unittest's `-v` lines,
read from the run's whole output (unittest writes no report file).

The report comes from code the agent wrote, like the exit code: a test
can forge either. It only ever narrows what counts as red.
"""

import re
import xml.etree.ElementTree as ET
from typing import Literal

from pydantic import BaseModel

type Format = Literal["junit", "unittest"]
type Outcome = Literal["passed", "failed", "error", "skipped"]

REPORT_ENV = "COFABRIQ_REPORT"  # the report file's path inside the sandbox
REPORT_FILE = "report.xml"  # its name in the run's report folder
REPORT_MAX = 20_000_000  # bytes of a report file read at most
# a failure that only says something is missing: the test imports what the
# fix would add (Python's; a JS import that fails breaks the type check)
_MISSING = re.compile(r"^\s*(?:E\s+)?(ImportError|ModuleNotFoundError)\b", re.M)


class ReportRule(BaseModel):
    """`report` of a `[[loop.suites]]` entry. `cmd`: the suite's command
    for a test run that writes the report (the paths appended), e.g.
    `pytest --junitxml=$COFABRIQ_REPORT`; Playwright's file goes in an
    environment variable, so it is a whole line, not a flag. Empty: the
    suite's own (unittest, whose `-v` output is the report)."""

    format: Format
    cmd: str = ""


class CaseResult(BaseModel):
    id: str  # `tests.test_x::test_y` (JUnit), `tests.test_x.T.test_y` (unittest)
    outcome: Outcome
    message: str = ""  # the failure's first line(s), for the dev and the agent


class Report(BaseModel):
    tests: list[CaseResult]
    # test files that didn't load (an import error, a syntax error): no
    # test in them ran, so nothing in them failed for the bug
    broken: list[CaseResult] = []

    def outcome(self, test_id: str) -> Outcome | None:
        return next((t.outcome for t in self.tests if t.id == test_id), None)

    @property
    def failed(self) -> list[CaseResult]:
        return [t for t in self.tests if t.outcome in ("failed", "error")]


class Unreadable(Exception):
    """The report isn't there or doesn't parse."""


def parse(fmt: Format, text: str) -> Report:
    return parse_junit(text) if fmt == "junit" else parse_unittest(text)


def parse_junit(text: str) -> Report:
    """JUnit XML, as pytest, vitest and Playwright write it. pytest marks a
    file that didn't load as a test case without a class, its error
    "collection failure"; vitest and Playwright as a failed case named
    after the file (no test inside it ran)."""
    try:
        root = ET.fromstring(text)  # no external entities; expat caps expansion
    except ET.ParseError as exc:
        raise Unreadable(f"report: {exc}") from exc
    tests: list[CaseResult] = []
    broken: list[CaseResult] = []
    for case in root.iter("testcase"):
        name, cls = case.get("name", ""), case.get("classname", "")
        failure, error = case.find("failure"), case.find("error")
        problem = failure if failure is not None else error
        message = _first_lines(problem) if problem is not None else ""
        if error is not None and (
            not cls or error.get("message") == "collection failure"
        ):
            broken.append(CaseResult(id=name, outcome="error", message=message))
            continue
        outcome: Outcome = (
            "failed"
            if failure is not None
            else "error"
            if error is not None
            else "skipped"
            if case.find("skipped") is not None
            else "passed"
        )
        if problem is not None and _file_level(name, cls, case.get("file", "")):
            broken.append(CaseResult(id=name, outcome="error", message=message))
            continue
        test_id = _junit_id(cls, name)
        tests.append(CaseResult(id=test_id, outcome=outcome, message=message))
    return Report(tests=tests, broken=broken)


def _junit_id(cls: str, name: str) -> str:
    """`classname::name`: pytest's `tests.test_x.T::test_y`, vitest's
    `src/x.test.ts::suite > case`. Stable between runs of the same files,
    which is all a comparison of two reports needs."""
    return f"{cls}::{name}" if cls else name


def _file_level(name: str, cls: str, file: str) -> bool:
    """A failure reported for a whole file (vitest, Playwright: the case's
    name is the file's path), not for a test in it."""
    return bool(name) and name in (cls, file)


def _first_lines(problem: ET.Element) -> str:
    """The failure's message attribute, else its text's last `E` lines."""
    message = problem.get("message") or ""
    text = problem.text or ""
    caught = [ln for ln in text.splitlines() if ln.startswith("E ")]
    body = "\n".join(caught[-3:]) if caught else text.strip()[-300:]
    return f"{message}\n{body}".strip()[:600]


# `test_y (tests.test_x.T.test_y) ... ok`, a subtest's line indented, with
# its parameters after the id; a docstring's first line may come between
# the id and ` ... ` (it goes on the next line), so the outcome is matched
# alone too
_UT_LINE = re.compile(r"^\s*(\w+) \(([\w.]+)\)(?: \(.*\))?(?: \.\.\. (.*))?$")
_UT_OUTCOME = re.compile(r"^.* \.\.\. (.*)$")
_UT_BLOCK = re.compile(r"^(?:FAIL|ERROR): (\w+) \(([\w.]+)\)", re.M)
_UT_RULE = re.compile(r"^(?:=|-){20,}$", re.M)
_UT_MAP: dict[str, Outcome] = {
    "ok": "passed",
    "FAIL": "failed",
    "ERROR": "error",
    "expected failure": "passed",
    "unexpected success": "failed",
}


def parse_unittest(text: str) -> Report:
    """`python -m unittest -v` output. A module that didn't import shows
    as `unittest.loader._FailedTest`; a subtest that fails marks its test
    failed (the worst of its lines wins)."""
    found: dict[str, Outcome] = {}
    pending: str | None = None
    for line in text.splitlines():
        m = _UT_LINE.match(line)
        if m:
            test_id, rest = m.group(2), m.group(3)
            pending = test_id
            if rest is None:
                continue
        elif pending is not None and (o := _UT_OUTCOME.match(line)):
            test_id, rest = pending, o.group(1)
        else:
            continue
        outcome = _ut_outcome(rest.strip())
        if outcome is not None:
            found[test_id] = _worse(found.get(test_id), outcome)
            pending = None
    if not found:
        raise Unreadable("no unittest -v lines in the output")
    messages = _ut_messages(text)
    tests: list[CaseResult] = []
    broken: list[CaseResult] = []
    for test_id, outcome in found.items():
        message = messages.get(test_id, "")
        case = CaseResult(id=test_id, outcome=outcome, message=message)
        (broken if "._FailedTest." in test_id else tests).append(case)
    return Report(tests=tests, broken=broken)


def _ut_outcome(rest: str) -> Outcome | None:
    if rest.startswith("skipped"):
        return "skipped"
    return _UT_MAP.get(rest)


_RANK: dict[Outcome, int] = {"passed": 0, "skipped": 1, "failed": 2, "error": 3}


def _worse(a: Outcome | None, b: Outcome) -> Outcome:
    return b if a is None or _RANK[b] > _RANK[a] else a


def _ut_messages(text: str) -> dict[str, str]:
    """Each FAIL/ERROR block's last line (the exception), by test id."""
    out: dict[str, str] = {}
    for m in _UT_BLOCK.finditer(text):
        block = _UT_RULE.split(text[m.end() :], maxsplit=2)
        body = block[1] if len(block) > 1 else ""
        lines = [ln for ln in body.strip().splitlines() if ln.strip()]
        if lines:
            out.setdefault(m.group(2), lines[-1].strip()[:600])
    return out


def red_why(report: Report) -> str:
    """Why a red run doesn't reproduce anything, "" when it does: a test
    file didn't load, no test failed, or every failure is a missing
    import."""
    if report.broken:
        files = "; ".join(f"{b.id}: {b.message}" for b in report.broken[:3])
        return f"A test file didn't load, so none of its tests ran: {files}"
    failed = report.failed
    if not report.tests:
        return "No test ran: the file didn't load, or holds no test."
    if not failed:
        n = len(report.tests)
        return f"No test failed ({n} ran): the run was red for another reason."
    if all(_MISSING.search(t.message) for t in failed):
        names = ", ".join(t.id for t in failed[:3])
        return (
            f"Every failing test ({names}) fails on an import of something that "
            "doesn't exist yet: that is what the fix would add, not the bug."
        )
    return ""
