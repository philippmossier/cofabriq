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

from cofabriq.eval.features import hidden_run, on_reference
from cofabriq.eval.loop import Judged
from cofabriq.git import git, try_git
from cofabriq.issues.github import Fixed
from cofabriq.issues.model import Issue
from cofabriq.loop.refine import Route
from cofabriq.loop.report import Report
from cofabriq.loop.run import (
    NOT_RED,
    CheckResult,
    LoopResult,
    LoopRules,
    baseline,
    is_test,
    not_red_why,
    run_tests,
)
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
    taken from `merge`), `support`: the test data and helpers they read
    (the target's `[loop] fixtures`: a `conftest.py`), placed from `merge`
    with them, never run. `size` by code files: 1 S, 2-3 M, more L."""

    repo: str
    number: int
    pr: int
    base: str
    merge: str
    route: Route
    size: Literal["S", "M", "L"]
    files: list[str]
    tests: list[str]
    support: list[str] = []  # sets from before: none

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


def split_files(
    files: list[str], rules: LoopRules
) -> tuple[list[str], list[str], list[str]]:
    """A fix's files as (code, tests, support): tests by the target's
    `[loop] tests` globs; support the other files its tests read, by its
    `fixtures` globs or in a test folder (`repro_dir`, a suite's `dir`: a
    `conftest.py` its `protected` keeps from the agent); code the rest
    without docs and changelog entries. The judge's split only: the
    agent's write boundaries stay the target's."""
    folders = {rules.repro_dir, *(s.dir for s in rules.suites)}
    in_folder = [f"{d.rstrip('/')}/**" for d in folders]
    tests = [f for f in files if is_test(f, rules.tests)]
    support = [
        f for f in files if f not in tests and is_test(f, [*rules.fixtures, *in_folder])
    ]
    code = [
        f
        for f in files
        if f not in tests and f not in support and not _NOT_CODE.search(f)
    ]
    return code, tests, support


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
    repo: str,
    fixed: Iterable[Fixed],
    clone: Path,
    rules: LoopRules,
    until: datetime | None = None,
) -> tuple[list[RealCase], list[Skipped]]:
    """Issues fixed by one merged pull request that closes only them, with
    code and tests in it, each with its base found in the clone. `until`:
    the set as it stood then (a rebuild of a frozen set's window): filed
    by then, and only the pull requests merged by then count."""
    cases: list[RealCase] = []
    skipped: list[Skipped] = []

    def skip(number: int, reason: str) -> None:
        skipped.append(Skipped(repo=repo, number=number, reason=reason))

    for f in fixed:
        closing = [c for c in f.closing if until is None or c.merged_at <= until]
        if until is not None and (f.created_at > until or not closing):
            skip(f.number, "after the window")
            continue
        if len(closing) != 1:
            skip(f.number, f"closed by {len(closing)} pull requests")
            continue
        pr = closing[0]
        if pr.issues > 1:
            # its tests check the other issues' behaviour too
            skip(f.number, "its pull request closes more issues")
            continue
        if pr.files is None:
            skip(f.number, "more than 100 files")
            continue
        code, tests, support = split_files(pr.files, rules)
        if not code or not tests:
            skip(f.number, "no code" if not code else "no test file")
            continue
        base = base_of(clone, pr.merge, pr.files)
        if base is None:
            skip(f.number, "no single base (rebased, or not in the clone)")
            continue
        # a support file the fix deleted isn't there to place
        support = [
            s for s in support if try_git(clone, "cat-file", "-e", f"{pr.merge}:{s}")[0]
        ]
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
                support=support,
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
    the hidden tests red there, green with the reference's code. `flips`
    (with per-test reports): the hidden tests that are not green on the
    base (failed, or never ran: their file didn't load) and green with the
    reference, the ones the fix made pass; None in proofs from before."""

    key: str
    checks: list[CheckResult]  # the checks red on the base
    flaky: list[str]
    red: CheckResult  # the hidden tests on the base
    green: CheckResult | None  # with the reference applied; None: no apply
    flips: list[str] | None = None

    @property
    def valid(self) -> bool:
        fixed = self.green is not None and self.green.ok
        flipped = self.flips is None or bool(self.flips)
        return not self.checks and not self.red.ok and fixed and flipped

    @property
    def reason(self) -> str:
        if self.checks:
            return "base red: " + ", ".join(c.name for c in self.checks)
        if self.red.ok:
            return "hidden tests green on the base"
        if self.green is None:
            return "reference doesn't apply"
        if not self.green.ok:
            return "hidden tests red with the reference"
        return "no hidden test flips (reports)" if self.flips == [] else ""


def prove(worktree: Path, case: RealCase, rules: LoopRules, sandbox: Sandbox) -> Proof:
    """On an installed worktree at the case's base; leaves it there."""
    red_checks, flaky = baseline(rules, worktree, sandbox)
    on_base = hidden_run(worktree, case.merge, case.tests, rules, sandbox, case.support)
    red = CheckResult.of("hidden", on_base.ran, keep_output=True)
    green: CheckResult | None = None
    flips: list[str] | None = None
    if apply_reference(worktree, case):
        fixed = hidden_run(
            worktree, case.merge, case.tests, rules, sandbox, case.support
        )
        green = CheckResult.of("hidden", fixed.ran, keep_output=True)
        flips = flipped(on_base.report, fixed.report)
    reset_hard(worktree, case.base)
    return Proof(
        key=case.key, checks=red_checks, flaky=flaky, red=red, green=green, flips=flips
    )


def flipped(base: Report | None, fixed: Report | None) -> list[str] | None:
    """The tests green with the fix and not on the base (failed there, or
    not run: a file that didn't load); None without both reports."""
    if base is None or fixed is None:
        return None
    green_on_base = {t.id for t in base.tests if t.outcome in ("passed", "skipped")}
    return [
        t.id for t in fixed.tests if t.outcome == "passed" and t.id not in green_on_base
    ]


# a failure that names what's missing: an import, an attribute, a name, a
# keyword argument (`TypeError: f() got an unexpected keyword argument 'x'`)
_NAMED = re.compile(
    r"cannot import name '(\w+)'|has no attribute '(\w+)'|name '(\w+)' is not "
    r"defined|No module named '[\w.]*?(\w+)'|unexpected keyword argument '(\w+)'"
)


class PerTest(BaseModel):
    """The hidden tests on the agent's code, test by test, against the
    proof's `flips`. Resolved: every flip green, nothing else red, every
    file loaded. `names`: the failing tests (or files) whose failure names
    something the merged fix added and the agent's change doesn't have (a
    private helper, a new keyword): the judge asks for the merged fix's
    exact API, which the issue may never have named. Counted apart."""

    flips: int
    fixed: int  # flips green on the agent's code
    not_fixed: list[str]  # flips not green
    broke: list[str]  # red, not a flip: green with the reference and the base
    broken: list[str]  # test files that didn't load
    names: list[str]  # of the above: failing on a name only the fix added

    @property
    def resolved(self) -> bool:
        return self.fixed == self.flips and not self.broke and not self.broken

    def resolved_on(self, scope: list[str]) -> bool:
        """Resolved on the flips in `scope` only (the screen's in-scope
        ones, `screen.in_scope_flips`): each green, nothing else red, every
        file loaded. A flip out of scope counts neither way."""
        missed = set(self.not_fixed).intersection(scope)
        return not missed and not self.broke and not self.broken

    @property
    def only_names(self) -> bool:
        """Not resolved, and every failure is on a name only the merged fix
        added."""
        failing = {*self.not_fixed, *self.broke, *self.broken}
        return not self.resolved and all(self._named(i) for i in failing)

    def _named(self, test_id: str) -> bool:
        """On the names list, or in a file there (a file that didn't load
        on such a name: none of its tests ran)."""
        return test_id in self.names or any(in_file(test_id, f) for f in self.names)


def in_file(test_id: str, file_id: str) -> bool:
    """A test's id under a file's (JUnit: `tests.test_x` holds
    `tests.test_x::t` and `tests.test_x.T::t`)."""
    module = test_id.split("::")[0]
    return module == file_id or module.startswith(f"{file_id}.")


def per_test(
    report: Report, flips: list[str], fix_added: str, agent_added: str
) -> PerTest:
    """`report`: the hidden tests on the agent's code; `fix_added` and
    `agent_added`: the lines the merged fix and the agent's change add."""
    outcome = {t.id: t.outcome for t in report.tests}
    flip_set = set(flips)
    not_fixed = [f for f in flips if outcome.get(f) != "passed"]
    broke = [t.id for t in report.failed if t.id not in flip_set]
    failing = {t.id: t.message for t in [*report.tests, *report.broken]}

    def only_in_fix(message: str) -> bool:
        m = _NAMED.search(message)
        name = next((g for g in m.groups() if g), "") if m else ""
        word = re.compile(rf"\b{re.escape(name)}\b")
        return (
            bool(name) and bool(word.search(fix_added)) and not word.search(agent_added)
        )

    names = [
        i
        for i in [*not_fixed, *broke, *(b.id for b in report.broken)]
        if only_in_fix(failing.get(i, ""))
    ]
    return PerTest(
        flips=len(flips),
        fixed=len(flips) - len(not_fixed),
        not_fixed=not_fixed,
        broke=broke,
        broken=[b.id for b in report.broken],
        names=names,
    )


def added_lines(patch: str) -> str:
    """The lines a unified diff adds, joined (file headers left out)."""
    return "\n".join(
        ln[1:]
        for ln in patch.splitlines()
        if ln.startswith("+") and not ln.startswith("+++")
    )


def fix_added(worktree: Path, case: RealCase) -> str:
    """The code lines the merged fix adds (its test files left out)."""
    return added_lines(git(worktree, "diff", case.base, case.merge, "--", *case.files))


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
    flips: list[str] | None = None,
) -> tuple[Judged, PerTest | None]:
    """Judge: the fix's own test files (from the merge) on the agent's code,
    when it went green, as whole files and (with the proof's `flips` and a
    report) test by test. Valid: the agent's test on the merge, the fix as
    it was made: green = it tests what the fix changed. Resets the code."""
    judge, valid, tests = None, None, None
    if result.status == "green":
        judge, tests = _judge(worktree, case, result, rules, sandbox, flips)
    if result.repro:  # last: it resets the code
        valid = on_reference(worktree, case.merge, result.repro, rules, sandbox)
    return Judged(result=result, judge=judge, valid=valid), tests


def _judge(
    worktree: Path,
    case: RealCase,
    result: LoopResult,
    rules: LoopRules,
    sandbox: Sandbox,
    flips: list[str] | None,
) -> tuple[CheckResult, PerTest | None]:
    hidden = hidden_run(worktree, case.merge, case.tests, rules, sandbox, case.support)
    judge = CheckResult.of("hidden", hidden.ran, keep_output=True)
    if not flips or hidden.report is None:
        return judge, None
    fix = fix_added(worktree, case)
    return judge, per_test(hidden.report, flips, fix, added_lines(result.diff))


class Rejudged(BaseModel):
    """A stored green run judged again (`eval real-rejudge`): its change
    replayed on the case's base. `repro`: the agent's test alone on the
    base, by its report ("" red for the bug, else why not; None without a
    report); `judge` whole files as before, `tests` test by test."""

    key: str
    applied: bool
    repro: str | None = None
    judge: CheckResult | None = None
    tests: PerTest | None = None


def judged_now(
    own: PerTest | None, this_run: Rejudged | None, by_case: Rejudged | None
) -> PerTest | None:
    """A result's test-by-test verdict as the judge gives it now: a rejudge
    of this very run first (made after a judge change), else the run's own,
    else a rejudge keyed by case only (from before rejudges named their
    run: it stood for the one green run from before reports)."""
    if this_run is not None and this_run.tests is not None:
        return this_run.tests
    return own or (by_case.tests if by_case else None)


def rejudge(
    worktree: Path,
    case: RealCase,
    result: LoopResult,
    rules: LoopRules,
    sandbox: Sandbox,
    flips: list[str] | None,
) -> Rejudged:
    """On an installed worktree at the case's base; leaves it there. The
    agent's test files first (its red, by the report), then, for a green
    run, the rest of its change and the hidden tests on that."""
    repro: str | None = None
    if result.repro and _apply(worktree, result.diff, include=result.repro):
        ran = run_tests(rules, result.repro, worktree, sandbox)
        repro = not_red_why(ran, NOT_RED) if ran.report is not None else None
    if result.status != "green":
        reset_hard(worktree, case.base)
        return Rejudged(key=case.key, applied=True, repro=repro)
    if not _apply(worktree, result.diff, exclude=result.repro):
        reset_hard(worktree, case.base)
        return Rejudged(key=case.key, applied=False, repro=repro)
    judge, tests = _judge(worktree, case, result, rules, sandbox, flips)
    reset_hard(worktree, case.base)
    return Rejudged(key=case.key, applied=True, repro=repro, judge=judge, tests=tests)


def _apply(
    worktree: Path,
    patch: str,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
) -> bool:
    """Part of a stored diff on the tree: only `include`'s paths, or all
    but `exclude`'s."""
    flags = [*(f"--include={p}" for p in include or [])]
    flags += [f"--exclude={p}" for p in exclude or []]
    ok, _ = try_git(worktree, "apply", "--whitespace=nowarn", *flags, input=patch)
    return ok
