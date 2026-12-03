"""`cofabriq eval real-set` / `real-proof` / `real`: the real-issue set
(0.10, `eval/real.py`)."""

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import typer
from pydantic import BaseModel, TypeAdapter

from cofabriq.cli.common import claude_code, eval_app, github, pick_only
from cofabriq.config import get_settings
from cofabriq.eval import loop as loop_eval
from cofabriq.eval import onboard as onboard_eval
from cofabriq.eval import real, stats
from cofabriq.eval import refine as refine_eval
from cofabriq.files import newest_by_key, write_atomic, write_stamped
from cofabriq.loop import refine as refine_mod
from cofabriq.loop import run as run_mod
from cofabriq.loop import worktree as worktree_mod
from cofabriq.loop.engine import AgentError, Guard, Guarded
from cofabriq.loop.run import CheckResult
from cofabriq.targets import clone_dir, repo_slug

REAL_SET = Path("evals/real.json")
REAL_REPOS = Path("evals/real-repos.toml")


def _rules(repo: str) -> run_mod.LoopRules | None:
    rules = run_mod.load_rules(get_settings().targets_dir, repo)
    if rules is None:
        typer.echo(f"  {repo:<36} skipped: no [loop] in targets/")
    return rules


def _clone(repo: str) -> Path:
    """The repo's clone at GitHub's default branch: every merge is in it."""
    clone = clone_dir(get_settings().clones_dir, repo)
    refine_mod.sync_clone(clone, f"https://github.com/{repo}", "HEAD")
    return clone


@eval_app.command("real-set")
def eval_real_set(
    repos: Path = REAL_REPOS, only: str | None = None, force: bool = False
) -> None:
    """Find and freeze the real-issue set: per repo of `repos` with a
    `[loop]`, issues filed from the cutoff on and closed as completed by
    one merged pull request with code and test files (the target's test
    globs), its base the merge's first parent, the issue's first body still
    there. Free (GitHub reads, git). Writes evals/real.json."""
    if REAL_SET.exists() and not force:
        typer.echo(f"{REAL_SET} is frozen; --force to rebuild it", err=True)
        raise typer.Exit(code=1)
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
        cases, skipped = real.candidates(repo, found, _clone(repo), rules.tests)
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
        found = rules[case.repo]
        if found is None:
            return None
        clone = clones[case.repo]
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


class RealRun(BaseModel):
    """One case through refine and the loop (`eval real`)."""

    refined: refine_mod.Refined | None = None
    judged: loop_eval.Judged | None = None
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
) -> None:
    """Refine and the loop on each proven case (the newest proof valid),
    the issue as first filed, the gates approved as written: resolved = the
    loop green and the fix's own test files (from the merge) green on the
    agent's code; valid = the agent's test green on the merge. Also refine's
    files hit@k against the fix's code files, per route and size, each rate
    with its Wilson interval. Paid (refine about $0.17, the loop $0.10 to
    $0.30 per case); no case starts once `budget` is spent, and the cases
    go round-robin over the repos, so a cut-off run samples every one. A
    case with a result is not run again (`--again`: it is); the report
    covers every case's newest result. Results in data/real/run-*.json."""
    settings = get_settings()
    proofs = newest_by_key(settings.real_dir, "proof-*.json", _proof)
    cases = pick_only(real.load_cases(REAL_SET), only, lambda c: c.key, "case")
    proven = real.interleave(
        [c for c in cases if c.key in proofs and proofs[c.key].valid]
    )
    # a case run before (not cut off by a budget) isn't paid for again
    done = newest_by_key(settings.real_dir, "run-*.json", _run, keep=_finished)
    ready = [c for c in proven if again or c.key not in done]
    typer.echo(
        f"{len(proven)} of {len(cases)} cases proven valid, "
        f"{len(proven) - len(ready)} run before, {len(ready)} to run"
    )
    rules = {r: _rules(r) for r in sorted({c.repo for c in ready})}
    clones = {r: _clone(r) for r in rules}
    reader = claude_code()
    editor = reader.editing(budget_usd=1.0)
    lock = threading.Lock()
    spent = [0.0]

    def run(case: real.RealCase) -> RealRun:
        with lock:
            if spent[0] >= budget:
                return RealRun(error="budget spent", cut=True)
        found = rules[case.repo]
        source = github(case.repo)
        if found is None or source is None:
            return RealRun(error="no [loop] or no GitHub token")
        issue, body = source.issue(case.number), source.first_body(case.number)
        if issue is None or body is None:
            return RealRun(error="issue or its first body gone")
        clone = clones[case.repo]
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
            judged = real.against_merge(result, worktree, case, found, sandbox)
        finally:
            worktree_mod.remove_worktree(clone, worktree)
        with lock:
            spent[0] += refined.run.cost_usd + result.cost_usd
        return RealRun(refined=refined, judged=judged, cut=real.agent_cut(result))

    with ThreadPoolExecutor(max_workers=workers) as pool:
        runs = dict(zip([c.key for c in ready], pool.map(run, ready), strict=True))
    out = write_stamped(settings.real_dir, "run", _runs, runs)
    every = done | {k: r for k, r in runs.items() if _finished(r)}
    _report([c for c in proven if c.key in every], every)
    cut = sum(not _finished(r) for r in runs.values())
    if cut:
        typer.echo(f"  {cut} cut off (budget, agent error): run again to score them")
    typer.echo(f"  this run ${spent[0]:.2f}  -> {out}")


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


def _report(cases: list[real.RealCase], runs: dict[str, RealRun]) -> None:
    scores: list[tuple[real.RealCase, loop_eval.BugResult]] = []
    hits: list[refine_eval.BugScore] = []
    for c in cases:
        r = runs[c.key]
        if r.refined is not None:
            hits.append(refine_eval.score_bug(c, r.refined.spec))
        if r.judged is None:
            typer.echo(f"  {c.key:<42} {c.route:<7} {c.size}  not run: {r.error}")
            continue
        sc = loop_eval.score_bug(c, r.judged)
        scores.append((c, sc))
        valid = {None: "-", True: "valid", False: "INVALID"}[sc.valid]
        verdict = "resolved" if sc.resolved else sc.status
        if sc.status == "green" and not sc.resolved:
            verdict = "judge red"
        typer.echo(
            f"  {c.key:<42} {c.route:<7} {c.size}  test {valid:<7} {verdict:<10} "
            f"{sc.attempts} tries  ${sc.cost_usd:.3f}"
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
