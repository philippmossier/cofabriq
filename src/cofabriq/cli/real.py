"""`cofabriq eval real-set` / `real-proof` / `real`: the real-issue set
(0.10, `eval/real.py`)."""

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time
from pathlib import Path

import typer
from pydantic import BaseModel, TypeAdapter

from cofabriq.cli.common import claude_code, eval_app, github, openai_key, pick_only
from cofabriq.config import get_settings
from cofabriq.eval import loop as loop_eval
from cofabriq.eval import onboard as onboard_eval
from cofabriq.eval import real, screen, stats
from cofabriq.eval import refine as refine_eval
from cofabriq.files import every_by_key, newest_by_key, write_atomic, write_stamped
from cofabriq.git import git
from cofabriq.loop import pins
from cofabriq.loop import refine as refine_mod
from cofabriq.loop import run as run_mod
from cofabriq.loop import worktree as worktree_mod
from cofabriq.loop.engine import AgentError, Guard, Guarded
from cofabriq.loop.run import CheckResult, LoopResult
from cofabriq.targets import clone_dir, repo_slug

REAL_SET = Path("evals/real.json")
REAL_REPOS = Path("evals/real-repos.toml")


def _rules(repo: str) -> run_mod.LoopRules | None:
    rules = run_mod.load_rules(get_settings().targets_dir, repo)
    if rules is None:
        typer.echo(f"  {repo:<36} skipped: no [loop] in targets/")
    return rules


def _at_base(case: real.RealCase, clone: Path) -> run_mod.LoopRules | None:
    """The case's rules with the tool versions its base pinned: the checks
    run what the repo ran then (`loop/pins.py`)."""
    targets = get_settings().targets_dir
    return run_mod.load_rules(targets, case.repo, pins.at(clone, case.base))


def _clone(repo: str) -> Path:
    """The repo's clone at GitHub's default branch: every merge is in it."""
    clone = clone_dir(get_settings().clones_dir, repo)
    refine_mod.sync_clone(clone, f"https://github.com/{repo}", "HEAD")
    return clone


@eval_app.command("real-set")
def eval_real_set(
    repos: Path = REAL_REPOS,
    only: str | None = None,
    force: bool = False,
    until: str | None = None,
) -> None:
    """Find and freeze the real-issue set: per repo of `repos` with a
    `[loop]`, issues filed from the cutoff on and closed as completed by
    one merged pull request that closes no other issue, with code and test
    files (the target's test globs), its base the merge's first parent, the
    issue's first body still there. `--until 2026-12-03`: filed and merged
    by the end of that day (UTC), the window of a set frozen then. Free
    (GitHub reads, git). Writes evals/real.json."""
    if REAL_SET.exists() and not force:
        typer.echo(f"{REAL_SET} is frozen; --force to rebuild it", err=True)
        raise typer.Exit(code=1)
    end = datetime.combine(date.fromisoformat(until), time.max, UTC) if until else None
    names = pick_only(onboard_eval.load_set(repos), only, lambda r: r, "repo")
    frozen: list[real.RealCase] = []
    for repo in names:
        rules = _rules(repo)
        source = github(repo)
        if source is None:
            typer.echo("needs a GitHub token (GITHUB_TOKEN)", err=True)
            raise typer.Exit(code=1)
        if rules is None:
            continue
        found = list(source.fixed(real.CUTOFF))
        cases, skipped = real.candidates(repo, found, _clone(repo), rules, end)
        kept: list[real.RealCase] = []
        for c in cases:
            if source.first_body(c.number) is None:
                skipped.append(
                    real.Skipped(repo=repo, number=c.number, reason="first body gone")
                )
            else:
                kept.append(c)
        why = Counter(s.reason for s in skipped)
        reasons = ", ".join(f"{r} {n}" for r, n in why.most_common())
        typer.echo(
            f"  {repo:<36} {len(found):>3} fixed, {len(kept):>3} kept"
            + (f" (left out: {reasons})" if reasons else "")
        )
        frozen += kept
    write_atomic(REAL_SET, real.cases_adapter.dump_json(frozen, indent=2) + b"\n")
    routes = Counter(c.route for c in frozen)
    sizes = Counter(c.size for c in frozen)
    typer.echo(
        f"{len(frozen)} cases -> {REAL_SET}  (bug {routes['bug']}, "
        f"feature {routes['feature']}; S {sizes['S']}, M {sizes['M']}, L {sizes['L']})"
    )


_proof = TypeAdapter(real.Proof)
_proofs = TypeAdapter(dict[str, real.Proof])


def _install_failed(case: real.RealCase, installed: CheckResult) -> real.Proof:
    return real.Proof(
        key=case.key, checks=[installed], flaky=[], red=installed, green=None
    )


@eval_app.command("real-proof")
def eval_real_proof(only: str | None = None, workers: int = 3) -> None:
    """Prove each case in the sandbox: on its base, the install and every
    check green, the fix's own test files (from the merge) red; with the
    fix's other changes applied, green. Free (no agent), needs podman;
    minutes per case (an install and the checks on each base). Results
    in data/real/proof-*.json; `eval real` runs only the valid ones."""
    settings = get_settings()
    cases = pick_only(real.load_cases(REAL_SET), only, lambda c: c.key, "case")
    rules = {r: _rules(r) for r in sorted({c.repo for c in cases})}
    clones = {r: _clone(r) for r in rules if rules[r] is not None}

    def prove(case: real.RealCase) -> real.Proof | None:
        if rules[case.repo] is None:
            return None
        clone = clones[case.repo]
        found = _at_base(case, clone)
        assert found is not None
        sandbox = run_mod.sandbox_for(found, case.repo)
        slug = f"{repo_slug(case.repo)}-{case.number}"
        worktree = settings.work_dir / f"real-proof-{slug}"
        worktree_mod.add_worktree(clone, worktree, case.base)
        try:
            installed = run_mod.install(found, worktree, sandbox, [])
            if not installed.ok:
                return _install_failed(case, installed)
            return real.prove(worktree, case, found, sandbox)
        finally:
            worktree_mod.remove_worktree(clone, worktree)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        proofs = dict(zip([c.key for c in cases], pool.map(prove, cases), strict=True))
    done = {k: p for k, p in proofs.items() if p is not None}
    for c in cases:
        p = done.get(c.key)
        if p is None:
            continue
        mark = "valid  " if p.valid else "INVALID"
        flaky = f"  flaky: {', '.join(p.flaky)}" if p.flaky else ""
        typer.echo(f"  {c.key:<42} {c.route:<7} {c.size}  {mark} {p.reason}{flaky}")
    out = write_stamped(settings.real_dir, "proof", _proofs, done)
    valid = sum(p.valid for p in done.values())
    why = Counter(p.reason for p in done.values() if not p.valid)
    typer.echo(f"  {valid}/{len(done)} valid  -> {out}")
    for reason, n in why.most_common():
        typer.echo(f"    {n:>3}  {reason}")


REAL_SCREEN = Path("evals/real-screen.json")
_screened = TypeAdapter(dict[str, screen.Screened])


def _scope(proofs: dict[str, real.Proof]) -> dict[str, list[str]]:
    """Per case the frozen screen let in, its proof's in-scope flips;
    nothing without `evals/real-screen.json`."""
    if not REAL_SCREEN.exists():
        return {}
    frozen = _screened.validate_json(REAL_SCREEN.read_bytes())
    scope: dict[str, list[str]] = {}
    for key, s in frozen.items():
        flips = proofs[key].flips if key in proofs else None
        kept = screen.in_scope_flips(flips or [], s.in_scope) if s.solvable else []
        if kept:
            scope[key] = kept
    return scope


@eval_app.command("real-screen")
def eval_real_screen(only: str | None = None, force: bool = False) -> None:
    """The solvable screen on every proven case (`eval/screen.py`): one
    LLM call reads the issue as first filed, the merged fix and its tests,
    and says whether the issue is enough to reach a fix the tests accept
    and which of the proof's flips check what it describes; the quote it
    gives is checked against the issue. Cached per repo in
    data/real/screen/ (about $0.001 per case), frozen to
    evals/real-screen.json (`--force` to rebuild; `--only` prints and
    freezes nothing). `eval real` reports the solvable cases apart."""
    settings = get_settings()
    if REAL_SCREEN.exists() and not force and only is None:
        typer.echo(f"{REAL_SCREEN} is frozen; --force to rebuild it", err=True)
        raise typer.Exit(code=1)
    proofs = newest_by_key(settings.real_dir, "proof-*.json", _proof)
    cases = pick_only(real.load_cases(REAL_SET), only, lambda c: c.key, "case")
    proven = [c for c in cases if c.key in proofs and proofs[c.key].valid]
    screener = screen.OpenAIScreener(openai_key())
    frozen: dict[str, screen.Screened] = {}
    costs: list[screen.ScreenRecord] = []  # the ones sent this run
    for repo in sorted({c.repo for c in proven}):
        source = github(repo)
        if source is None:
            typer.echo("needs a GitHub token (GITHUB_TOKEN)", err=True)
            raise typer.Exit(code=1)
        clone = _clone(repo)
        jobs: list[screen.Job] = []
        for c in (c for c in proven if c.repo == repo):
            issue, body = source.issue(c.number), source.first_body(c.number)
            flips = proofs[c.key].flips
            if issue is None or body is None or not flips:
                typer.echo(f"  {c.key:<42} skipped: issue, first body or flips gone")
                continue
            fix = git(clone, "diff", c.base, c.merge, "--", *c.files)
            tests = git(clone, "diff", c.base, c.merge, "--", *c.tests, *c.support)
            jobs.append(
                screen.Job(c.key, c.number, issue.title, body, fix, tests, flips)
            )
        path = settings.real_dir / "screen" / f"{repo_slug(repo)}.json"
        done, batch = screen.screen_all(jobs, path, screener, on_done=costs.append)
        for job in jobs:
            r = done[job.number]
            frozen[job.key] = screen.Screened(enough=r.enough, in_scope=r.in_scope)
            mark = (
                "solvable"
                if r.solvable
                else "not enough"
                if not r.enough
                else "no flip in scope"
            )
            kept = len(screen.in_scope_flips(job.flips, r.in_scope))
            typer.echo(
                f"  {job.key:<42} {mark:<16} in scope {kept}/{len(job.flips)} flips"
                + ("" if r.quote_found else "  (quote not in the issue)")
            )
        typer.echo(f"  {repo}: {batch.sent} screened, {batch.cached} cached")
    solvable = sum(s.solvable for s in frozen.values())
    spent = sum(r.cost_usd for r in costs)
    typer.echo(
        f"{solvable} of {len(frozen)} proven cases solvable  (this run ${spent:.3f})"
    )
    if only is None:
        write_atomic(REAL_SCREEN, _screened.dump_json(frozen, indent=2) + b"\n")
        typer.echo(f"  -> {REAL_SCREEN}")


class RealRun(BaseModel):
    """One case through refine and the loop (`eval real`)."""

    refined: refine_mod.Refined | None = None
    judged: loop_eval.Judged | None = None
    # the judge test by test (0.10, a proof with flips and a report)
    tests: real.PerTest | None = None
    error: str = ""
    # stopped before a verdict: the budget, or an agent error (a usage
    # limit, a timeout) in refine or ending a run that didn't go green;
    # not scored, run again by the next `eval real`
    cut: bool = False


_run = TypeAdapter(RealRun)
_runs = TypeAdapter(dict[str, RealRun])


@eval_app.command("real")
def eval_real(
    only: str | None = None,
    workers: int = 3,
    budget: float = typer.Option(25.0, help="Stop starting cases past this (USD)."),
    again: bool = typer.Option(False, help="Run cases that have a result too."),
    rounds: int = typer.Option(1, min=1, max=5, help="Results per case (k)."),
) -> None:
    """Refine and the loop on each proven case (the newest proof valid),
    the issue as first filed, the gates approved as written: resolved = the
    loop green and the fix's own test files (from the merge) green on the
    agent's code; valid = the agent's test green on the merge. Also refine's
    files hit@k against the fix's code files, per route and size, each rate
    with its Wilson interval. Paid (refine about $0.17, the loop $0.10 to
    $0.30 per case); no case starts once `budget` is spent, and the cases
    go round-robin over the repos, so a cut-off run samples every one. A
    case with `rounds` results is not run again (`--again`: one more each);
    `--rounds k` runs each case until it has k (one round per pass, each
    its own file), and the report pools the first k of each case, plus
    the cases resolved in all k and in any. Results in
    data/real/run-*.json."""
    settings = get_settings()
    proofs = newest_by_key(settings.real_dir, "proof-*.json", _proof)
    cases = pick_only(real.load_cases(REAL_SET), only, lambda c: c.key, "case")
    proven = real.interleave(
        [c for c in cases if c.key in proofs and proofs[c.key].valid]
    )
    # a result (not cut off by a budget) isn't paid for again
    files: dict[str, list[Path]] = {}  # each result's run file
    done = every_by_key(
        settings.real_dir, "run-*.json", _run, keep=_finished, sources=files
    )
    want = {c.key: len(done.get(c.key, [])) + 1 if again else rounds for c in proven}
    missing = sum(max(0, want[c.key] - len(done.get(c.key, []))) for c in proven)
    typer.echo(
        f"{len(proven)} of {len(cases)} cases proven valid, "
        f"{missing} results to run ({rounds} per case)"
    )
    rules = {r: _rules(r) for r in sorted({c.repo for c in proven})}
    clones = {r: _clone(r) for r in rules}
    reader = claude_code()
    editor = reader.editing(budget_usd=1.0)
    lock = threading.Lock()
    spent = [0.0]

    def run(case: real.RealCase) -> RealRun:
        with lock:
            if spent[0] >= budget:
                return RealRun(error="budget spent", cut=True)
        source = github(case.repo)
        clone = clones[case.repo]
        found = _at_base(case, clone)
        if found is None or source is None:
            return RealRun(error="no [loop] or no GitHub token")
        issue, body = source.issue(case.number), source.first_body(case.number)
        if issue is None or body is None:
            return RealRun(error="issue or its first body gone")
        slug = f"{repo_slug(case.repo)}-{case.number}"
        tree = settings.work_dir / f"real-refine-{slug}"
        worktree_mod.add_worktree(clone, tree, case.base)
        try:
            refined = refine_mod.refine(
                real.as_filed(issue, body),
                tree,
                reader,
                case.route,
                testing=run_mod.testing_note(found),
            )
        except AgentError as exc:
            return RealRun(error=f"refine: {exc}", cut=True)
        except refine_mod.NoCriteria as exc:
            return RealRun(error=f"refine: {exc}")
        finally:
            worktree_mod.remove_worktree(clone, tree)
        worktree = settings.work_dir / f"real-{slug}"
        sandbox = run_mod.sandbox_for(found, case.repo)
        try:
            result = run_mod.run_loop(
                repo=case.repo,
                number=case.number,
                commit=case.base,
                spec=refined.spec,
                clone=clone,
                worktree=worktree,
                repro_file=None,
                rules=found,
                agent=Guarded(editor, Guard(settings.run_budget_usd)),
                sandbox=sandbox,
                route=case.route,
            )
            judged, tests = real.against_merge(
                result, worktree, case, found, sandbox, proofs[case.key].flips
            )
        finally:
            worktree_mod.remove_worktree(clone, worktree)
        with lock:
            spent[0] += refined.run.cost_usd + result.cost_usd
        return RealRun(
            refined=refined, judged=judged, tests=tests, cut=real.agent_cut(result)
        )

    cut = 0
    # one round per pass, each its own file; two more passes for cases an
    # agent error cut off, then they wait for the next `eval real`
    for _ in range(max(want.values(), default=0) + 2):
        if spent[0] >= budget:
            break
        ready = [c for c in proven if len(done.get(c.key, [])) < want[c.key]]
        if not ready:
            break
        with ThreadPoolExecutor(max_workers=workers) as pool:
            got = dict(zip([c.key for c in ready], pool.map(run, ready), strict=True))
        out = write_stamped(settings.real_dir, "run", _runs, got)
        typer.echo(f"  {len(got)} run  -> {out}")
        for key, r in got.items():
            if _finished(r):
                done.setdefault(key, []).append(r)
                files.setdefault(key, []).append(out)
        cut = sum(not _finished(r) for r in got.values())
        if cut == len(got):  # nothing finished: an agent limit, not a round
            break
    rejudged = newest_by_key(settings.real_dir, "rejudge-*.json", _rejudged)
    # the first k per case: a case with more (an earlier, larger k) would
    # weigh more in the pooled rate
    pooled = {
        key: list(zip(runs, files[key], strict=True))[: want[key]]
        for key, runs in done.items()
        if key in want
    }
    _report([c for c in proven if c.key in pooled], pooled, rejudged, _scope(proofs))
    if cut:
        typer.echo(f"  {cut} cut off (budget, agent error): run again to score them")
    typer.echo(f"  this run ${spent[0]:.2f}")


_rejudged = TypeAdapter(real.Rejudged)
_rejudges = TypeAdapter(dict[str, real.Rejudged])


@eval_app.command("real-rejudge")
def eval_real_rejudge(only: str | None = None, workers: int = 3) -> None:
    """The stored runs of `eval real` judged again with per-test reports,
    free (no agent; podman, an install per case): each run's change
    replayed on its case's base, the agent's test alone (red for the bug
    by its report, or why not), and for a green run the hidden tests test
    by test against the newest proof's `flips` (`real-proof` again first,
    for proofs from before them). Every finished run, each keyed by its run
    file (`run_key`): after a judge change, `eval real`'s report counts
    each result as the judge judges it now. Results in
    data/real/rejudge-*.json."""
    settings = get_settings()
    proofs = newest_by_key(settings.real_dir, "proof-*.json", _proof)
    files: dict[str, list[Path]] = {}
    runs = every_by_key(
        settings.real_dir, "run-*.json", _run, keep=_finished, sources=files
    )
    cases = pick_only(real.load_cases(REAL_SET), only, lambda c: c.key, "case")
    todo = [
        (c, r.judged.result, run_key(c, path))
        for c in cases
        for r, path in zip(runs.get(c.key, []), files.get(c.key, []), strict=True)
        if r.judged and r.judged.result.repro
    ]
    missing = {
        c.key for c, _, _ in todo if c.key in proofs and proofs[c.key].flips is None
    }
    typer.echo(
        f"{len(todo)} stored runs with a test of the agent's"
        + (f"; {len(missing)} proofs without flips: run real-proof" if missing else "")
    )
    rules = {r: _rules(r) for r in sorted({c.repo for c, _, _ in todo})}
    clones = {r: _clone(r) for r in rules if rules[r] is not None}

    def one(job: tuple[real.RealCase, LoopResult, str]) -> real.Rejudged | None:
        case, result, key = job
        if rules[case.repo] is None:
            return None
        clone = clones[case.repo]
        found = _at_base(case, clone)
        assert found is not None
        sandbox = run_mod.sandbox_for(found, case.repo)
        # one worktree per run: a case's rounds may replay side by side
        slug = f"{repo_slug(case.repo)}-{case.number}-{key.rsplit('-', 1)[-1]}"
        worktree = settings.work_dir / f"real-rejudge-{slug}"
        worktree_mod.add_worktree(clone, worktree, case.base)
        try:
            installed = run_mod.install(found, worktree, sandbox, [])
            if not installed.ok:
                return real.Rejudged(key=case.key, applied=False)
            proof = proofs.get(case.key)
            flips = proof.flips if proof else None
            return real.rejudge(worktree, case, result, found, sandbox, flips)
        finally:
            worktree_mod.remove_worktree(clone, worktree)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        keys = [key for _, _, key in todo]
        got = dict(zip(keys, pool.map(one, todo), strict=True))
    done = {k: v for k, v in got.items() if v is not None}
    out = write_stamped(settings.real_dir, "rejudge", _rejudges, done)
    valid = [c for c in cases if c.key in proofs and proofs[c.key].valid]
    scored = sum(len(runs.get(c.key, [])) for c in valid)
    _rejudge_report(keys, done, scored)
    typer.echo(f"  -> {out}")


def run_key(case: real.RealCase, run_file: Path) -> str:
    """One stored result: its case and the run file it is in (a case has
    one result per file)."""
    return f"{case.key}@{run_file.stem}"


def _rejudge_report(
    keys: list[str], done: dict[str, real.Rejudged], scored: int
) -> None:
    """Per run, then the totals; the resolved rates over every scored
    result (`scored`: of a proven case, finished), as `eval real` counts."""
    reds = [d for d in done.values() if d.repro is not None]
    false_red = [d for d in reds if d.repro]
    for key in keys:
        d = done.get(key)
        if d is None:
            continue
        repro = "-" if d.repro is None else "red" if not d.repro else "NOT RED"
        line = f"  {key:<62} test {repro:<7}"
        if not d.applied:
            line += " change doesn't apply"
        elif d.tests is not None:
            t = d.tests
            verdict = "resolved" if t.resolved else "names" if t.only_names else "red"
            whole = "green" if d.judge and d.judge.ok else "red"
            line += (
                f" files {whole:<5} tests {t.fixed}/{t.flips} fixed, "
                f"{len(t.broke)} broke, {len(t.broken)} unloaded  {verdict}"
            )
        typer.echo(line)
        if d.repro:
            typer.echo(f"      {d.repro.splitlines()[0][:150]}")
    typer.echo(
        f"  the agent's test, by its report: {len(reds) - len(false_red)} of "
        f"{len(reds)} red for the bug, {len(false_red)} red for another reason"
    )
    judged = [d for d in done.values() if d.tests is not None]
    if judged:
        n = scored
        whole = sum(bool(d.judge and d.judge.ok) for d in judged)
        per = sum(d.tests.resolved for d in judged if d.tests)
        names = sum(d.tests.only_names for d in judged if d.tests)
        typer.echo(
            f"  of {n} runs: resolved by whole files {stats.rate(whole, n)}, "
            f"test by test {stats.rate(per, n)}; {names} more red only on a "
            "name the merged fix added"
        )


def _finished(r: RealRun) -> bool:
    """Run to a verdict (refine finding no criteria counts). A loop's own
    record says whether an agent error ended it; a refine error from before
    `cut` (the first runs, 2026-12-03) is read off its text."""
    if r.judged is not None:
        return not real.agent_cut(r.judged.result)
    before_cut = r.error == "budget spent" or r.error.startswith(
        "refine: claude run failed"
    )
    return not (r.cut or before_cut)


def _mark(*, ok: bool, in_scope: bool, named: bool, green: bool) -> str:
    """One result's mark in `_report`'s per-case line."""
    if ok:
        return "R"
    if in_scope:
        return "r"
    if named:
        return "n"
    return "x" if green else "."


def _pooled(by_case: dict[str, list[bool]]) -> str:
    """Every result pooled, and per case resolved in every result and in any."""
    n = sum(map(len, by_case.values()))
    resolved = sum(sum(v) for v in by_case.values())
    every = sum(all(v) for v in by_case.values())
    some = sum(any(v) for v in by_case.values())
    k = max(map(len, by_case.values()))
    return (
        f"resolved {stats.rate(resolved, n)} of every result; of {len(by_case)} "
        f"cases, in every result {every}, in any {some} (up to {k} each)"
    )


def _report(
    cases: list[real.RealCase],
    runs: dict[str, list[tuple[RealRun, Path]]],
    rejudged: dict[str, real.Rejudged],
    scope: dict[str, list[str]],
) -> None:
    """Per case (one mark per result: R resolved, r resolved on the issue's
    own tests only, n red only on a name the merged fix added, x judged
    red, . not green, - not run; `s`: screened in) and per group, every
    result pooled; the judge test by test where there is one (a
    `real-rejudge` of that run, made with the judge as it is now, else the
    run's own, else a rejudge by case for a run from before reports),
    whole files otherwise. `scope`: the in-scope flips of each case the
    screen let in (`evals/real-screen.json`); those cases are also judged
    on them alone, the solvable number, printed first."""
    scores: list[tuple[real.RealCase, loop_eval.BugResult]] = []
    hits: list[refine_eval.BugScore] = []
    by_case: dict[str, list[bool]] = {}
    solvable: dict[str, list[bool]] = {}
    names = 0
    for c in cases:
        marks: list[str] = []
        for r, path in runs[c.key]:
            if r.refined is not None:
                hits.append(refine_eval.score_bug(c, r.refined.spec))
            if r.judged is None:
                marks.append("-")
                continue
            sc = loop_eval.score_bug(c, r.judged)
            scores.append((c, sc))
            tests = real.judged_now(
                r.tests,
                rejudged.get(run_key(c, path)),
                rejudged.get(c.key) if sc.status == "green" else None,
            )
            ok = tests.resolved if tests else sc.resolved
            by_case.setdefault(c.key, []).append(ok)
            # without a per-test verdict, whole files: stricter, never looser
            in_scope = c.key in scope and (
                tests.resolved_on(scope[c.key]) if tests else ok
            )
            if c.key in scope:
                solvable.setdefault(c.key, []).append(in_scope)
            named = bool(tests and tests.only_names)
            names += named
            green = sc.status == "green"
            marks.append(_mark(ok=ok, in_scope=in_scope, named=named, green=green))
        cost = sum(s.cost_usd for k, s in scores if k.key == c.key)
        typer.echo(
            f"  {c.key:<42} {'s' if c.key in scope else ' '} {c.route:<7} {c.size}  "
            f"{' '.join(marks):<10} ${cost / max(1, len(marks)):.3f}/run"
        )
    if solvable:
        typer.echo(f"  solvable {_pooled(solvable)}")
    if by_case:
        typer.echo(
            f"  all      {_pooled(by_case)}; {names} more red only on a name "
            "the merged fix added"
        )
    groups = [
        ("all", [s for _, s in scores]),
        *[(r, [s for c, s in scores if c.route == r]) for r in ("bug", "feature")],
        *[(f"size {z}", [s for c, s in scores if c.size == z]) for z in "SML"],
    ]
    for label, group in groups:
        t = loop_eval.summarize(group)
        if t.n:
            typer.echo(
                f"  {label:<8} n={t.n:<3} resolved {stats.share(t.resolved, t.n)}  "
                f"reproduced {t.reproduced:.2f}  valid {t.valid:.2f}  "
                f"green {t.green:.2f}  first try {t.first_try:.2f}  "
                f"${t.cost_usd:.3f}/case"
            )
    if hits:
        n = len(hits)
        at1, at3 = sum(h.hit[1] for h in hits), sum(h.hit[3] for h in hits)
        typer.echo(
            f"  refine   files hit@1 {stats.rate(at1, n)}  hit@3 {stats.rate(at3, n)}"
        )
