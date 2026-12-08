"""Per-test reports (`loop/report.py`) and the red they decide: parsed from
real pytest and unittest runs on the host, and through the reproducer."""

import shlex
import sys
from pathlib import Path

import pytest

from cofabriq.loop.report import (
    CaseResult,
    Report,
    ReportRule,
    Unreadable,
    parse_junit,
    parse_unittest,
    red_why,
)
from cofabriq.loop.run import (
    NOT_RED,
    LoopRules,
    Reported,
    Suite,
    load_rules,
    not_red_why,
    run_tests,
)
from tests.builders import AGENT_RULES
from tests.fakes import EditingAgent, HostSandbox, loop, write

PY = shlex.quote(sys.executable)
FAILS = "def test_fails():\n    assert 1 == 2\n\n\ndef test_passes():\n    pass\n"
BROKEN = "from nowhere_at_all import thing\n\n\ndef test_x():\n    assert thing\n"
MISSING = "def test_new():\n    from os import not_there_yet  # noqa\n"
UT_FAILS = (
    "import unittest\n\n\nclass T(unittest.TestCase):\n"
    "    def test_fails(self):\n        self.assertEqual(1, 2)\n\n"
    "    def test_raises(self):\n        raise KeyError('k')\n\n"
    "    def test_sub(self):\n"
    "        for i in range(2):\n"
    "            with self.subTest(i=i):\n                self.assertEqual(i, 0)\n\n"
    "    def test_doc(self):\n        '''A docstring line.'''\n\n"
    "    @unittest.skip('later')\n    def test_skip(self):\n        pass\n"
)


def rules(fmt: str, cmd: str) -> LoopRules:
    suite = Suite(
        name="unit",
        suffix=".py",
        cmd="false",  # never run: the report's command is
        dir="tests",
        report=ReportRule.model_validate({"format": fmt, "cmd": cmd}),
    )
    return AGENT_RULES.model_copy(update={"suites": [suite]})


PYTEST = rules(
    "junit", f"{PY} -B -m pytest -p no:cacheprovider --junitxml=$COFABRIQ_REPORT"
)
UNITTEST = rules("unittest", f"{PY} -B -m unittest -v")


def run_files(tmp_path: Path, r: LoopRules, files: dict[str, str]) -> Reported:
    worktree = tmp_path / "w"
    for path, text in files.items():
        (worktree / path).parent.mkdir(parents=True, exist_ok=True)
        (worktree / path).write_text(text)
    return run_tests(r, list(files), worktree, HostSandbox())


def test_pytest_report_tells_a_failing_test_from_a_file_that_did_not_load(
    tmp_path: Path,
) -> None:
    alone = run_files(tmp_path / "a", PYTEST, {"test_a.py": FAILS})
    assert alone.report is not None
    assert {(c.id, c.outcome) for c in alone.report.tests} == {
        ("test_a::test_fails", "failed"),
        ("test_a::test_passes", "passed"),
    }
    # with a file that doesn't load, pytest stops before any test runs
    t = run_files(tmp_path / "b", PYTEST, {"test_a.py": FAILS, "test_b.py": BROKEN})
    assert t.report is not None and not t.ran.ok and t.report.tests == []
    assert [b.id for b in t.report.broken] == ["test_b"]
    assert "nowhere_at_all" in t.report.broken[0].message
    assert red_why(t.report).startswith("A test file didn't load")
    # nothing written into the worktree: the report lives next to it
    assert sorted(p.name for p in (tmp_path / "b" / "w").iterdir()) == [
        "test_a.py",
        "test_b.py",
    ]
    assert [p.name for p in (tmp_path / "b").iterdir()] == ["w"]  # and is gone


def test_a_failing_test_is_red_and_a_missing_import_is_not(tmp_path: Path) -> None:
    red = run_files(tmp_path / "a", PYTEST, {"test_a.py": FAILS})
    assert not_red_why(red, NOT_RED) == ""
    missing = run_files(tmp_path / "b", PYTEST, {"test_m.py": MISSING})
    assert "fails on an import" in not_red_why(missing, NOT_RED)


def test_no_test_run_and_no_report_are_not_red(tmp_path: Path) -> None:
    empty = run_files(tmp_path / "a", PYTEST, {"test_e.py": "x = 1\n"})
    assert not empty.ran.ok and empty.report is not None  # pytest exit 5
    assert not_red_why(empty, NOT_RED).startswith("No test ran")
    silent = run_files(tmp_path / "b", rules("junit", "false"), {"test_a.py": FAILS})
    assert silent.unreadable == "unit: no report written"
    assert "left no report" in not_red_why(silent, NOT_RED)


def test_a_green_run_is_not_red_whatever_its_report(tmp_path: Path) -> None:
    green = run_files(tmp_path, PYTEST, {"test_g.py": "def test_ok():\n    pass\n"})
    assert green.ran.ok and not_red_why(green, NOT_RED) == NOT_RED


def test_unittest_lines_with_subtests_docstrings_and_a_module_that_did_not_load(
    tmp_path: Path,
) -> None:
    t = run_files(tmp_path, UNITTEST, {"test_u.py": UT_FAILS, "test_c.py": BROKEN})
    assert t.report is not None
    outcomes = {c.id.split(".")[-1]: c.outcome for c in t.report.tests}
    assert outcomes == {
        "test_fails": "failed",
        "test_raises": "error",
        "test_sub": "failed",  # one subtest failed
        "test_doc": "passed",
        "test_skip": "skipped",
    }
    assert [b.id for b in t.report.broken] == ["unittest.loader._FailedTest.test_c"]
    raises = next(c for c in t.report.tests if c.id.endswith("test_raises"))
    assert raises.message == "KeyError: 'k'"


def test_unittest_output_without_its_lines_is_unreadable() -> None:
    with pytest.raises(Unreadable):
        parse_unittest("Traceback (most recent call last):\nboom\n")


def test_junit_from_vitest_marks_a_file_that_failed_to_load() -> None:
    xml = """<testsuites><testsuite name="src/a.test.ts">
      <testcase classname="src/a.test.ts" name="sums &gt; adds" time="0.01">
        <failure message="expected 3 to be 4" type="AssertionError"/></testcase>
      <testcase classname="src/a.test.ts" name="sums &gt; ok"/>
    </testsuite><testsuite name="src/b.test.ts">
      <testcase classname="src/b.test.ts" name="src/b.test.ts">
        <failure message="Failed to load url ./nope"/></testcase>
    </testsuite></testsuites>"""
    r = parse_junit(xml)
    assert [(c.id, c.outcome) for c in r.tests] == [
        ("src/a.test.ts::sums > adds", "failed"),
        ("src/a.test.ts::sums > ok", "passed"),
    ]
    assert [b.id for b in r.broken] == ["src/b.test.ts"]


def test_junit_that_does_not_parse_is_unreadable() -> None:
    with pytest.raises(Unreadable):
        parse_junit("<testsuites><testcase")


def test_red_why_needs_one_failure_that_is_not_a_missing_import() -> None:
    def case(outcome: str, message: str = "") -> CaseResult:
        return CaseResult.model_validate(
            {"id": "t", "outcome": outcome, "message": message}
        )

    assert red_why(Report(tests=[case("failed", "assert 1 == 2")])) == ""
    assert red_why(Report(tests=[case("error", "KeyError: 'k'")])) == ""
    missing = Report(tests=[case("failed", "ModuleNotFoundError: No module named x")])
    assert "import" in red_why(missing)
    both = Report(tests=[case("failed", "ImportError: x"), case("failed", "assert")])
    assert red_why(both) == ""  # one real failure is enough
    assert red_why(Report(tests=[case("passed"), case("skipped")])).startswith(
        "No test failed (2 ran)"
    )


# the reproducer with a reported suite: a test file whose run writes JUnit
# to $COFABRIQ_REPORT, red until src/a.ts says "fixed"
JUNIT_REPRO = """\
c='<testcase classname="a" name="t"><failure message="still the bug"/></testcase>'
s=1
if grep -q fixed "$(dirname "$0")/a.ts"; then
  c='<testcase classname="a" name="t"/>'
  s=0
fi
[ -n "$COFABRIQ_REPORT" ] && echo "<testsuites>$c</testsuites>" > "$COFABRIQ_REPORT"
exit $s
"""
JUNIT_BROKEN = """\
e='<error message="collection failure">ImportError</error>'
echo "<testsuites><testcase classname='' name='a'>$e</testcase></testsuites>" \\
  > "$COFABRIQ_REPORT"
exit 1
"""
SH = AGENT_RULES.model_copy(
    update={
        "suites": [
            Suite(
                name="sh",
                suffix=".test.sh",
                cmd="sh",
                dir="src/repro",
                report=ReportRule(format="junit"),
            )
        ]
    }
)


def test_the_reproducer_sends_back_a_test_file_that_did_not_load(
    tmp_path: Path,
) -> None:
    agent = EditingAgent(
        write("src/a.test.sh", JUNIT_BROKEN),  # red by its exit code only
        write("src/a.test.sh", JUNIT_REPRO),
        write("src/a.ts", "fixed\n"),
    )
    result, _, _ = loop(tmp_path, agent, planted=False, rules=SH)
    first, second = result.reproduce
    assert not first.green and "A test file didn't load" in first.checks[0].output
    assert "A test file didn't load" in agent.prompts[1]  # the next try is told
    assert second.green and result.status == "green"


def test_every_shipped_suite_writes_a_report() -> None:
    for path in sorted(Path("targets").glob("*.toml")):
        found = load_rules(Path("targets"), path.stem.replace("-", "/", 1))
        for suite in found.suites if found else []:
            assert suite.report is not None, f"{path.name}: {suite.name}"
