"""The real-issue set (0.10): issues fixed upstream, filed after the agent
model's training cutoff, each judged by the tests its own fix added.

The removed-feature mechanism (`eval/features.py`) with real history: the
base is the commit the fixing pull request merged onto, the reference is
its merge commit, and the pull request's test files at the merge are the
hidden judge. The issue goes in as first filed (`first_body`), without
comments: what a maintainer saw before anyone worked on it.

Three commands: `eval real-set` finds and freezes the cases (GitHub reads
and git only), `eval real-proof` proves each in the sandbox (free: the base
green, the hidden tests red on it and green with the reference's code
changes), `eval real` refines and runs the loop on the proven ones (paid).
"""

import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from cofabriq.eval.features import hidden_tests, on_reference
from cofabriq.eval.loop import Judged
from cofabriq.git import git, try_git
from cofabriq.issues.github import Fixed
from cofabriq.issues.model import Issue
from cofabriq.loop.refine import Route
from cofabriq.loop.run import CheckResult, LoopResult, LoopRules, baseline, is_test
from cofabriq.loop.sandbox import Sandbox
from cofabriq.loop.worktree import reset_hard

# the agent model's training cutoff (`claude-opus-5-5`: June 2026); an issue
# filed before it may be in what the model learned, fix included
CUTOFF = datetime(2026, 7, 1, tzinfo=UTC)
# files a fix changes that are not code: refine's truth leaves them out
_NOT_CODE = re.compile(r"(^|/)(docs?|changelog|changes|news)/|\.(md|rst|txt)$", re.I)
_FEATURE = re.compile(r"feature|enhancement", re.I)


class RealCase(BaseModel):
    """One issue its pull request fixed. `files`: the code files the fix
    changes (refine's truth), `tests`: its test files (the hidden judge,
    taken from `merge`). `size` by code files: 1 S, 2-3 M, more L."""

    repo: str
    number: int
    pr: int
    base: str
    merge: str
    route: Route
    size: Literal["S", "M", "L"]
    files: list[str]
    tests: list[str]

    @property
    def key(self) -> str:
        return f"{self.repo}#{self.number}"


cases_adapter = TypeAdapter(list[RealCase])


def load_cases(path: Path) -> list[RealCase]:
    return cases_adapter.validate_json(path.read_bytes())


def interleave(cases: list[RealCase]) -> list[RealCase]:
    """Round-robin over the repos, each repo's order kept: a run its budget
    cuts off is still a sample of every repo, not the first ones whole."""
    by_repo: dict[str, list[RealCase]] = {}
    for c in cases:
        by_repo.setdefault(c.repo, []).append(c)
    queues = list(by_repo.values())
    out: list[RealCase] = []
    for i in range(max((len(q) for q in queues), default=0)):
        out += [q[i] for q in queues if i < len(q)]
    return out


def route_of(kinds: list[str]) -> Route:
    """The feature route for an issue typed or labelled as a feature or an
    enhancement, the bug route otherwise."""
    return "feature" if any(_FEATURE.search(k) for k in kinds) else "bug"


def size_of(files: list[str]) -> Literal["S", "M", "L"]:
    return "S" if len(files) <= 1 else "M" if len(files) <= 3 else "L"


class Skipped(BaseModel):
    """A candidate left out of the set, and why (printed, not frozen)."""

    repo: str
    number: int
    reason: str


def split_files(files: list[str], test_globs: list[str]) -> tuple[list[str], list[str]]:
    """A fix's files as (code, tests): tests by the target's `[loop] tests`
    globs, code without docs and changelog entries."""
    tests = [f for f in files if is_test(f, test_globs)]
    code = [f for f in files if f not in tests and not _NOT_CODE.search(f)]
    return code, tests


def base_of(clone: Path, merge: str, files: list[str]) -> str | None:
    """The commit the pull request landed on: the merge commit's first
    parent, when the change between them is exactly the pull request's
    files (a merge or a squash). None for a rebase of several commits,
    where the first parent holds part of the change, or a merge not in the
    clone."""
    found, _ = try_git(clone, "cat-file", "-e", f"{merge}^{{commit}}")
    if not found:
        return None
    parent = git(clone, "rev-parse", f"{merge}^1").strip()
    changed = git(clone, "diff", "--name-only", parent, merge).split()
    return parent if set(changed) == set(files) else None


def candidates(
    repo: str, fixed: Iterable[Fixed], clone: Path, test_globs: list[str]
) -> tuple[list[RealCase], list[Skipped]]:
    """Issues fixed by one merged pull request with code and tests in it,
    each with its base found in the clone."""
    cases: list[RealCase] = []
    skipped: list[Skipped] = []

    def skip(number: int, reason: str) -> None:
        skipped.append(Skipped(repo=repo, number=number, reason=reason))

    for f in fixed:
        if len(f.closing) != 1:
            skip(f.number, f"closed by {len(f.closing)} pull requests")
            continue
        pr = f.closing[0]
        if pr.files is None:
            skip(f.number, "more than 100 files")
            continue
        code, tests = split_files(pr.files, test_globs)
        if not code or not tests:
            skip(f.number, "no code" if not code else "no test file")
            continue
        base = base_of(clone, pr.merge, pr.files)
        if base is None:
            skip(f.number, "no single base (rebased, or not in the clone)")
            continue
        cases.append(
            RealCase(
                repo=repo,
                number=f.number,
                pr=pr.number,
                base=base,
                merge=pr.merge,
                route=route_of(f.kinds),
                size=size_of(code),
                files=code,
                tests=tests,
            )
        )
    return cases, skipped


def as_filed(issue: Issue, body: str) -> Issue:
    """The issue as a maintainer first saw it: its first body, open, no
    comments, no link to what closed it."""
    return issue.model_copy(
        update={
            "body": body,
            "state": "open",
            "state_reason": None,
            "closed_at": None,
            "closed_by": None,
            "comments": [],
            "comment_count": 0,
            "duplicate_of": [],
            "duplicates": [],
        }
    )


def apply_reference(worktree: Path, case: RealCase) -> bool:
    """The fix's non-test changes on the tree (its code, docs and changelog
    as merged): what the hidden tests have to pass with."""
    others = [f for f in _changed(worktree, case) if f not in case.tests]
    patch = git(worktree, "diff", "--binary", case.base, case.merge, "--", *others)
    ok, _ = try_git(worktree, "apply", "--whitespace=nowarn", input=patch)
    return ok


def _changed(worktree: Path, case: RealCase) -> list[str]:
    return git(worktree, "diff", "--name-only", case.base, case.merge).split()


class Proof(BaseModel):
    """One case checked on its base: every check green (twice red = not),
    the hidden tests red there, green with the reference's code."""

    key: str
    checks: list[CheckResult]  # the checks red on the base
    flaky: list[str]
    red: CheckResult  # the hidden tests on the base
    green: CheckResult | None  # with the reference applied; None: no apply

    @property
    def valid(self) -> bool:
        fixed = self.green is not None and self.green.ok
        return not self.checks and not self.red.ok and fixed

    @property
    def reason(self) -> str:
        if self.checks:
            return "base red: " + ", ".join(c.name for c in self.checks)
        if self.red.ok:
            return "hidden tests green on the base"
        if self.green is None:
            return "reference doesn't apply"
        return "" if self.green.ok else "hidden tests red with the reference"


def prove(worktree: Path, case: RealCase, rules: LoopRules, sandbox: Sandbox) -> Proof:
    """On an installed worktree at the case's base; leaves it there."""
    red_checks, flaky = baseline(rules, worktree, sandbox)
    red = hidden_tests(worktree, case.merge, case.tests, rules, sandbox)
    green: CheckResult | None = None
    if apply_reference(worktree, case):
        green = hidden_tests(worktree, case.merge, case.tests, rules, sandbox)
    reset_hard(worktree, case.base)
    return Proof(key=case.key, checks=red_checks, flaky=flaky, red=red, green=green)


def agent_cut(result: LoopResult) -> bool:
    """The run ended on an agent error and isn't green: no verdict on the
    agent's work (a usage limit fails every attempt after it)."""
    tries = [*result.reproduce, *result.attempts]
    return result.status != "green" and bool(tries) and bool(tries[-1].error)


def against_merge(
    result: LoopResult,
    worktree: Path,
    case: RealCase,
    rules: LoopRules,
    sandbox: Sandbox,
) -> Judged:
    """Judge: the fix's own test files (from the merge) on the agent's code,
    when it went green. Valid: the agent's test on the merge, the fix as
    it was made: green = it tests what the fix changed. Resets the code."""
    judge, valid = None, None
    if result.status == "green":
        judge = hidden_tests(worktree, case.merge, case.tests, rules, sandbox)
    if result.repro:  # last: it resets the code
        valid = on_reference(worktree, case.merge, result.repro, rules, sandbox)
    return Judged(result=result, judge=judge, valid=valid)
