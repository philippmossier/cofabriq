from datetime import UTC, datetime
from pathlib import Path

from cofabriq.eval.real import (
    RealCase,
    against_merge,
    agent_cut,
    as_filed,
    base_of,
    candidates,
    interleave,
    prove,
    route_of,
    size_of,
    split_files,
)
from cofabriq.issues.github import Closing, Fixed
from cofabriq.loop.engine import AgentError, AgentRun
from cofabriq.loop.run import Check, LoopRules, run_loop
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
    assert split_files(files, GLOBS) == (["src/x.py"], ["tests/test_x.sh"])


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
    fixed = [
        Fixed(7, at, ["bug"], [Closing(8, merge, files)]),
        Fixed(9, at, [], [Closing(10, merge, ["README.md"])]),
        Fixed(11, at, [], [Closing(12, merge, None)]),
        Fixed(13, at, [], [Closing(14, merge, files), Closing(15, merge, files)]),
    ]
    cases, skipped = candidates("o/r", fixed, clone, GLOBS)
    assert cases == [case(base, merge)]
    assert {s.number: s.reason for s in skipped} == {
        9: "no code",
        11: "more than 100 files",
        13: "closed by 2 pull requests",
    }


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
    judged = against_merge(result, worktree, case(base, merge), RULES, sandbox)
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


def test_interleave_samples_every_repo_in_order() -> None:
    def c(repo: str, n: int) -> RealCase:
        return case("b", "m").model_copy(update={"repo": repo, "number": n})

    cases = [c("a/a", 1), c("a/a", 2), c("a/a", 3), c("b/b", 4), c("c/c", 5)]
    assert [x.number for x in interleave(cases)] == [1, 4, 5, 2, 3]
