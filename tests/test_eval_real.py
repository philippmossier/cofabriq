from datetime import UTC, datetime
from pathlib import Path

from cofabriq.eval.features import hidden_run
from cofabriq.eval.real import (
    PerTest,
    RealCase,
    Rejudged,
    added_lines,
    against_merge,
    agent_cut,
    as_filed,
    base_of,
    candidates,
    flipped,
    in_file,
    interleave,
    judged_now,
    per_test,
    prove,
    rejudge,
    route_of,
    size_of,
    split_files,
)
from cofabriq.issues.github import Closing, Fixed
from cofabriq.loop.engine import AgentError, AgentRun
from cofabriq.loop.report import CaseResult, Report, ReportRule
from cofabriq.loop.run import Check, LoopRules, Suite, run_loop
from cofabriq.loop.worktree import add_worktree, remove_worktree
from tests.builders import issue, spec
from tests.fakes import EditingAgent, HostSandbox, write
from tests.gitrepo import commit_all, git, init_repo

GLOBS = ["tests/test_*.sh"]
# the repo's own test: red while lib.sh says "bug"
FIX_TEST = '! grep -q bug "$(dirname "$0")/../lib.sh"\n'
RULES = LoopRules(
    image="img",
    install="true",
    repro_dir="tests",
    repro="sh",
    checks=[Check(name="types", cmd="! grep -rq TYPEERR lib.sh")],
    tests=GLOBS,
)


def fixed_upstream(tmp_path: Path) -> tuple[Path, str, str]:
    """A repo with a bug, then a merge-like fix commit: the code, a doc and
    a new test file. (clone, base, merge)"""
    clone = init_repo(tmp_path / "clone", {"lib.sh": "bug\n", "README.md": "r\n"})
    base = git(clone, "rev-parse", "HEAD")
    (clone / "lib.sh").write_text("fixed\n")
    (clone / "README.md").write_text("r, fixed\n")
    (clone / "tests").mkdir()
    (clone / "tests/test_lib.sh").write_text(FIX_TEST)
    commit_all(clone, "fix #7 (#8)")
    return clone, base, git(clone, "rev-parse", "HEAD")


def case(base: str, merge: str) -> RealCase:
    return RealCase(
        repo="o/r",
        number=7,
        pr=8,
        base=base,
        merge=merge,
        route="bug",
        size="S",
        files=["lib.sh"],
        tests=["tests/test_lib.sh"],
    )


def test_route_and_size() -> None:
    assert route_of(["type: enhancement"]) == "feature"
    assert route_of(["Feature"]) == "feature"
    assert route_of(["bug", "needs triage"]) == "bug"
    assert route_of([]) == "bug"
    assert [size_of(["a"] * n) for n in (1, 2, 3, 4)] == ["S", "M", "M", "L"]


def test_split_leaves_docs_and_changelog_out_of_the_code() -> None:
    files = [
        "src/x.py",
        "tests/test_x.sh",
        "changelog/123.bugfix.rst",
        "docs/usage.md",
        "CHANGES.rst",
    ]
    assert split_files(files, RULES) == (["src/x.py"], ["tests/test_x.sh"], [])


def test_split_takes_test_data_apart_from_code_and_tests() -> None:
    # in the test folder (`repro_dir`), or a fixtures glob anywhere
    rules = RULES.model_copy(update={"fixtures": ["src/**/fixtures/**"]})
    files = ["src/x.py", "tests/test_x.sh", "tests/conftest.sh", "src/fixtures/a"]
    assert split_files(files, rules) == (
        ["src/x.py"],
        ["tests/test_x.sh"],
        ["tests/conftest.sh", "src/fixtures/a"],
    )


def test_base_is_the_first_parent_when_it_holds_the_whole_change(
    tmp_path: Path,
) -> None:
    clone, base, merge = fixed_upstream(tmp_path)
    files = ["lib.sh", "README.md", "tests/test_lib.sh"]
    assert base_of(clone, merge, files) == base
    # a rebase of two commits: the first parent already holds part of it
    assert base_of(clone, merge, [*files, "other.sh"]) is None
    assert base_of(clone, "0" * 40, files) is None  # not in the clone


def test_candidates_keep_one_pull_request_with_code_and_tests(
    tmp_path: Path,
) -> None:
    clone, base, merge = fixed_upstream(tmp_path)
    files = ["lib.sh", "README.md", "tests/test_lib.sh"]
    at = datetime(2026, 8, 1, tzinfo=UTC)
    later = datetime(2026, 9, 1, tzinfo=UTC)

    def pr(n: int, files: list[str] | None, merged: datetime = at) -> Closing:
        return Closing(n, merge, files, merged, issues=1)

    fixed = [
        Fixed(7, at, ["bug"], [pr(8, files)]),
        Fixed(9, at, [], [pr(10, ["README.md"])]),
        Fixed(11, at, [], [pr(12, None)]),
        Fixed(13, at, [], [pr(14, files), pr(15, files)]),
        Fixed(16, at, [], [Closing(17, merge, files, at, issues=2)]),
        Fixed(18, later, [], [pr(19, files, later)]),
        Fixed(20, at, [], [pr(21, files, later)]),
        # a second pull request after the window: as it stood, one
        Fixed(22, at, ["bug"], [pr(23, files), pr(24, files, later)]),
    ]
    cases, skipped = candidates("o/r", fixed, clone, RULES, until=at)
    kept = case(base, merge)
    assert cases == [kept, kept.model_copy(update={"number": 22, "pr": 23})]
    assert {s.number: s.reason for s in skipped} == {
        9: "no code",
        11: "more than 100 files",
        13: "closed by 2 pull requests",
        16: "its pull request closes more issues",
        18: "after the window",  # filed after it
        20: "after the window",  # merged after it
    }


SUPPORTED_TEST = '. "$(dirname "$0")/conftest.sh" && grep -qx "$WANT" lib.sh\n'


def test_the_fix_s_test_data_goes_with_its_tests(tmp_path: Path) -> None:
    """pydantic-settings#916: the fix's test reads a fixture its
    `conftest.py` added; judged without it, a right fix is red."""
    clone = init_repo(tmp_path / "clone", {"lib.sh": "bug\n"})
    base = git(clone, "rev-parse", "HEAD")
    (clone / "lib.sh").write_text("fixed\n")
    (clone / "tests").mkdir()
    (clone / "tests/test_lib.sh").write_text(SUPPORTED_TEST)
    (clone / "tests/conftest.sh").write_text("WANT=fixed\n")
    commit_all(clone, "fix #7 (#8)")
    merge = git(clone, "rev-parse", "HEAD")
    files = ["lib.sh", "tests/test_lib.sh", "tests/conftest.sh"]
    at = datetime(2026, 8, 1, tzinfo=UTC)
    fixed = [Fixed(7, at, [], [Closing(8, merge, files, at, issues=1)])]
    [c], _ = candidates("o/r", fixed, clone, RULES)
    assert (c.files, c.support) == (["lib.sh"], ["tests/conftest.sh"])
    worktree = tmp_path / "w"
    add_worktree(clone, worktree, base)
    (worktree / "lib.sh").write_text("fixed\n")  # the agent's right fix
    sandbox = HostSandbox()
    alone = hidden_run(worktree, merge, c.tests, RULES, sandbox)
    placed = hidden_run(worktree, merge, c.tests, RULES, sandbox, c.support)
    assert not alone.ran.ok and placed.ran.ok
    # put back: the base had neither
    assert not any((worktree / "tests").iterdir())
    remove_worktree(clone, worktree)


def test_the_issue_goes_in_as_first_filed() -> None:
    closed = issue(7, "t", "edited body", comments=[("the fix is in #8", False)])
    filed = as_filed(closed.model_copy(update={"state": "closed"}), "first body")
    assert filed.body == "first body" and filed.comments == []
    assert filed.state == "open" and filed.comment_count == 0


def test_proof_red_on_the_base_green_with_the_reference(tmp_path: Path) -> None:
    clone, base, merge = fixed_upstream(tmp_path)
    worktree = tmp_path / "w"
    add_worktree(clone, worktree, base)
    proof = prove(worktree, case(base, merge), RULES, HostSandbox())
    assert proof.valid and proof.reason == ""
    assert not proof.red.ok and proof.green is not None and proof.green.ok
    # left at the base: the reference's code and the hidden test gone again
    assert (worktree / "lib.sh").read_text() == "bug\n"
    assert not (worktree / "tests").exists()
    remove_worktree(clone, worktree)


def test_a_base_that_is_already_fixed_is_not_valid(tmp_path: Path) -> None:
    clone, _, merge = fixed_upstream(tmp_path)
    worktree = tmp_path / "w"
    add_worktree(clone, worktree, merge)
    proof = prove(worktree, case(merge, merge), RULES, HostSandbox())
    assert not proof.valid and proof.reason == "hidden tests green on the base"
    remove_worktree(clone, worktree)


def test_judged_by_the_fix_s_own_test(tmp_path: Path) -> None:
    clone, base, merge = fixed_upstream(tmp_path)
    agent = EditingAgent(
        write("tests/test_mine.sh", 'grep -q fixed "$(dirname "$0")/../lib.sh"\n'),
        write("lib.sh", "fixed\n"),
    )
    worktree = tmp_path / "w"
    sandbox = HostSandbox()
    result = run_loop(
        repo="o/r",
        number=7,
        commit=base,
        spec=spec("lib.sh", tests=("tests/test_mine.sh",)),
        clone=clone,
        worktree=worktree,
        repro_file=None,
        rules=RULES,
        agent=agent,
        sandbox=sandbox,
    )
    judged, tests = against_merge(result, worktree, case(base, merge), RULES, sandbox)
    assert tests is None  # no report rule, no flips: whole files only
    assert result.status == "green" and not agent_cut(result)
    assert judged.judge is not None and judged.judge.ok  # the fix's test passes
    assert judged.valid is not None and judged.valid.ok  # mine passes on the merge
    remove_worktree(clone, worktree)


def test_a_run_a_usage_limit_ended_is_cut_not_failed(tmp_path: Path) -> None:
    clone, base, _ = fixed_upstream(tmp_path)

    def limited(prompt: str, schema: dict[str, object], cwd: Path) -> AgentRun:
        raise AgentError("You've hit your 5-hour limit")

    worktree = tmp_path / "w"
    result = run_loop(
        repo="o/r",
        number=7,
        commit=base,
        spec=spec("lib.sh", tests=("tests/test_mine.sh",)),
        clone=clone,
        worktree=worktree,
        repro_file=None,
        rules=RULES,
        agent=limited,
        sandbox=HostSandbox(),
    )
    assert result.status != "green" and agent_cut(result)
    remove_worktree(clone, worktree)


# per-test reports: the repo's test writes JUnit, one case red while lib.sh
# says "bug", one green either way
REPORTED_TEST = """\
c='<testcase classname="lib" name="stays"/>'
if grep -q bug "$(dirname "$0")/../lib.sh"; then
  f='<testcase classname="lib" name="fixed"><failure message="still bug"/></testcase>'
  s=1
else
  f='<testcase classname="lib" name="fixed"/>'
  s=0
fi
[ -n "$COFABRIQ_REPORT" ] && echo "<testsuites>$c$f</testsuites>" > "$COFABRIQ_REPORT"
exit $s
"""
REPORTED = RULES.model_copy(
    update={
        "suites": [
            Suite(
                name="sh",
                suffix=".sh",
                cmd="sh",
                dir="tests",
                report=ReportRule(format="junit"),
            )
        ]
    }
)


def test_proof_names_the_tests_the_fix_flips(tmp_path: Path) -> None:
    clone, base, _ = fixed_upstream(tmp_path)
    (clone / "tests/test_lib.sh").write_text(REPORTED_TEST)
    commit_all(clone, "the test reports")
    merge = git(clone, "rev-parse", "HEAD")
    worktree = tmp_path / "w"
    add_worktree(clone, worktree, base)
    c = case(base, merge)
    proof = prove(worktree, c, REPORTED, HostSandbox())
    assert proof.valid and proof.flips == ["lib::fixed"]  # "stays" was green
    # a stored green run replayed: its test red for the bug, the flip fixed
    agent = EditingAgent(
        write("tests/test_mine.sh", REPORTED_TEST),
        write("lib.sh", "fixed\n"),
    )
    work = tmp_path / "run"
    sandbox = HostSandbox()
    result = run_loop(
        repo="o/r",
        number=7,
        commit=base,
        spec=spec("lib.sh", tests=("tests/test_mine.sh",)),
        clone=clone,
        worktree=work,
        repro_file=None,
        rules=REPORTED,
        agent=agent,
        sandbox=sandbox,
    )
    assert result.status == "green"
    again = rejudge(worktree, c, result, REPORTED, sandbox, proof.flips)
    assert again.applied and again.repro == ""
    assert again.tests is not None and again.tests.resolved
    assert (worktree / "lib.sh").read_text() == "bug\n"  # left at the base
    remove_worktree(clone, worktree)
    remove_worktree(clone, work)


def report(*cases: tuple[str, str, str]) -> Report:
    return Report(
        tests=[
            CaseResult.model_validate({"id": i, "outcome": o, "message": m})
            for i, o, m in cases
        ]
    )


def test_flipped_counts_a_test_that_did_not_run_on_the_base() -> None:
    base = report(("a", "failed", ""), ("b", "passed", ""))
    fixed = report(("a", "passed", ""), ("b", "passed", ""), ("c", "passed", ""))
    assert flipped(base, fixed) == ["a", "c"]  # c: its file didn't load
    assert flipped(None, fixed) is None


def test_per_test_tells_not_fixed_broke_and_names_only_the_fix_added() -> None:
    on_agent = report(
        ("a", "passed", ""),
        ("b", "failed", "ImportError: cannot import name '_split' from 'pkg'"),
        ("c", "failed", "assert 1 == 2"),  # green on the base: broke
    )
    fix = "def _split(x):\n    return x\n"
    t = per_test(on_agent, ["a", "b"], fix, "def split(x): ...")
    assert (t.flips, t.fixed, t.not_fixed, t.broke) == (2, 1, ["b"], ["c"])
    assert t.names == ["b"] and not t.resolved and not t.only_names  # c broke
    named = on_agent.tests[1].message
    alone = report(("a", "passed", ""), ("b", "failed", named))
    only = per_test(alone, ["a", "b"], fix, "")
    assert only.only_names and not only.resolved
    # the agent added the same name: the failure is its own, not the API's
    own = per_test(on_agent, ["a", "b"], fix, "def _split(y): ...")
    assert own.names == []


def test_a_file_that_did_not_load_on_a_name_covers_its_tests() -> None:
    # tests.test_u imports `_helper`, which only the merged fix has: none
    # of its tests ran, and every one of them is red on that name
    t = PerTest(
        flips=3,
        fixed=1,
        not_fixed=["tests.test_u::a", "tests.test_u.T::b"],
        broke=[],
        broken=["tests.test_u"],
        names=["tests.test_u"],
    )
    assert t.only_names and not t.resolved
    other = t.model_copy(update={"not_fixed": [*t.not_fixed, "tests.test_v::c"]})
    assert not other.only_names  # a red test elsewhere is the agent's
    assert not in_file("tests.test_uv::a", "tests.test_u")


def test_resolved_on_the_issues_own_tests_only() -> None:
    # the fix also renamed a keyword the issue never asked for: its test
    # stays red on the agent's code, the issue's own test is green
    t = PerTest(
        flips=2,
        fixed=1,
        not_fixed=["tests.test_x::renamed_kw"],
        broke=[],
        broken=[],
        names=[],
    )
    assert not t.resolved
    assert t.resolved_on(["tests.test_x::the_bug"])
    assert not t.resolved_on(["tests.test_x::the_bug", "tests.test_x::renamed_kw"])
    # a test that was green before and is red now counts in any scope
    broke = t.model_copy(update={"broke": ["tests.test_y::old"]})
    assert not broke.resolved_on(["tests.test_x::the_bug"])
    unloaded = t.model_copy(update={"broken": ["tests.test_z"]})
    assert not unloaded.resolved_on(["tests.test_x::the_bug"])


def test_a_rejudge_of_the_run_wins_over_its_own_verdict() -> None:
    def verdict(fixed: int) -> PerTest:
        return PerTest(
            flips=2, fixed=fixed, not_fixed=[], broke=[], broken=[], names=[]
        )

    old, now = verdict(0), verdict(2)
    this_run = Rejudged(key="o/r#7", applied=True, tests=now)
    assert judged_now(old, this_run, None) == now  # the judge was fixed since
    # a rejudge with no verdict (not applied, not green): the run's own
    assert judged_now(old, Rejudged(key="o/r#7", applied=False), None) == old
    by_case = Rejudged(key="o/r#7", applied=True, tests=now)
    assert judged_now(None, None, by_case) == now  # a run from before reports
    assert judged_now(old, None, by_case) == old


def test_added_lines_leaves_headers_out() -> None:
    patch = "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n"
    assert added_lines(patch) == "new"


def test_interleave_samples_every_repo_in_order() -> None:
    def c(repo: str, n: int) -> RealCase:
        return case("b", "m").model_copy(update={"repo": repo, "number": n})

    cases = [c("a/a", 1), c("a/a", 2), c("a/a", 3), c("b/b", 4), c("c/c", 5)]
    assert [x.number for x in interleave(cases)] == [1, 4, 5, 2, 3]
