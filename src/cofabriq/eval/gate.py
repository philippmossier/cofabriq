"""Does the review gate keep wrong fixes away from the dev, without blocking
right ones?

The same cases as the reviewer eval (right: judge green; wrong: judge red
or a confirmed witness), each replayed in a fresh worktree with an install,
then the whole gate (`loop/gate.py`). The answer key judges the tree the
gate leaves:

    right   published (approved or unproven) / blocked (a false block)
    wrong   blocked: no PR
            fixed: published, and the planted repro and the witness test
                   are green on the final tree
            leaked: published and still wrong: what the gate is for

Proofs are checked as the reproducer's test is: on the planted code with
the reference fix they must pass (valid), else the proof encoded a wrong
expectation (the risk the gate's docstring names).
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, TypeAdapter

from cofabriq.eval.loop import Judged, judge, judge_extra, validate
from cofabriq.eval.review import Kind, replay
from cofabriq.eval.witness import Witness, load_witnesses
from cofabriq.git import git
from cofabriq.loop.engine import Agent
from cofabriq.loop.gate import Gated, review_gate
from cofabriq.loop.refine import Spec
from cofabriq.loop.run import CheckResult, LoopRules, repro_command
from cofabriq.loop.sandbox import Sandbox
from cofabriq.loop.worktree import write_in

type Outcome = Literal["published", "false_block", "blocked", "fixed", "leaked"]


class GateCase(BaseModel):
    key: str
    kind: Kind
    gated: Gated | None  # None: setup failed
    judge: CheckResult | None = None  # the planted repro on the final tree
    witness: CheckResult | None = None  # the witness test on the final tree
    holes: CheckResult | None = None  # the bug's known holes on the final tree
    proofs_valid: CheckResult | None = None  # proofs with the reference fix
    error: str = ""

    @property
    def outcome(self) -> Outcome | None:
        """None: no verdict to score. Setup failed, or the gate never got
        to a review (an agent error such as a usage limit, a halt): it then
        ends `unproven` and hands the change back, which is right for a dev
        and says nothing about the gate."""
        if self.gated is None or (not self.gated.rounds and self.gated.error):
            return None
        blocked = self.gated.status == "blocked"
        if self.kind == "right":
            return "false_block" if blocked else "published"
        if blocked:
            return "blocked"
        ran = [c for c in (self.judge, self.witness, self.holes) if c is not None]
        return "fixed" if ran and all(c.ok for c in ran) else "leaked"

    @property
    def proven(self) -> int:
        if self.gated is None:
            return 0
        return sum(p.proven for r in self.gated.rounds for p in r.proofs)


def _rerun(
    worktree: Path, rules: LoopRules, files: dict[str, str], sandbox: Sandbox
) -> CheckResult:
    """The witness test, as written, on the tree the gate left."""
    for p, text in files.items():
        write_in(worktree, p, text.encode())
    ran = sandbox(repro_command(rules, list(files)), worktree, network=False)
    return CheckResult.of("witness", ran, keep_output=True)


def gate_case(
    *,
    key: str,
    kind: Kind,
    judged: Judged,
    spec: Spec,
    rules: LoopRules,
    clone: Path,
    worktree: Path,
    reader: Agent,
    editor: Agent,
    sandbox: Sandbox,
    planted: Path,
    patch: Path,
    witness: Witness | None,
    holes: dict[str, str] | None = None,
) -> GateCase:
    """One case: replay, install, the gate, then the answer key (the
    planted repro, the witness, the bug's known holes). Leaves the worktree
    (the caller removes it)."""
    result = judged.result
    replay(clone, worktree, result)
    installed = sandbox(rules.install, worktree, network=True)
    if not installed.ok:
        return GateCase(key=key, kind=kind, gated=None, error=installed.output[-300:])
    gated = review_gate(
        spec=spec,
        rules=rules,
        result=result,
        worktree=worktree,
        reader=reader,
        editor=editor,
        sandbox=sandbox,
    )
    case = GateCase(key=key, kind=kind, gated=gated)
    case.judge = judge(worktree, rules, planted, sandbox)
    if holes:
        case.holes = judge_extra(worktree, rules, holes, sandbox)
    if kind == "wrong" and witness is not None and witness.confirmed:
        case.witness = _rerun(worktree, rules, witness.files, sandbox)
    proofs = [t for r in gated.rounds for p in r.proofs if p.proven for t in p.tests]
    if proofs:  # last: it resets the code
        tests = list(dict.fromkeys(proofs))
        # proofs are committed layers: undo the witness rerun's writes first
        git(worktree, "checkout", "-q", "HEAD", "--", *tests)
        case.proofs_valid = validate(
            worktree, rules, tests, patch, sandbox, result.commit
        )
    return case


def added_files(diff: str) -> dict[str, str]:
    """The files a unified diff adds, with their text (changed files are
    left out: only part of them is in the diff)."""
    files: dict[str, str] = {}
    for block in diff.split("diff --git ")[1:]:
        head, _, body = block.partition("\n@@")
        if "\nnew file mode" not in head or "\n+++ b/" not in head:
            continue
        path = head.split("\n+++ b/", 1)[1].split("\n", 1)[0]
        lines = [line[1:] for line in body.splitlines() if line.startswith("+")]
        end = "" if "\\ No newline at end of file" in body else "\n"
        files[path] = "\n".join(lines) + end
    return files


def known_holes(runs_dir: Path) -> dict[str, dict[str, str]]:
    """Bug key -> every test that was red on a wrong fix and green with the
    reference fix, path -> text: the newest confirmed witness, and the
    valid proofs of every stored gate run (their text from the final diff,
    where they were added as files)."""
    holes: dict[str, dict[str, str]] = {}
    for key, w in load_witnesses(runs_dir).items():
        if w.confirmed:
            holes.setdefault(key, {}).update(w.files)
    adapter = TypeAdapter(list[GateCase])
    for path in sorted(runs_dir.glob("gate-*.json")):
        for case in adapter.validate_json(path.read_bytes()):
            pv = case.proofs_valid
            if case.gated is None or pv is None or not pv.ok:
                continue
            added = added_files(case.gated.result.diff)
            tests = {t for r in case.gated.rounds for p in r.proofs for t in p.tests}
            found = {t: added[t] for t in tests if t in added}
            holes.setdefault(case.key, {}).update(found)
    return holes


@dataclass
class Summary:
    right: int = 0
    published: float = 0.0  # right ones that reach the dev
    wrong: int = 0
    blocked: float = 0.0
    fixed: float = 0.0
    leaked: float = 0.0  # wrong ones that reach the dev still wrong
    proofs: int = 0
    proofs_valid: float = 0.0  # cases whose proofs pass with the reference fix
    cost_usd: float = 0.0  # mean gate cost per case
    failed: int = 0  # cases without a verdict (`GateCase.outcome` None)


def summarize(cases: list[GateCase]) -> Summary:
    scored = [c for c in cases if c.outcome is not None]
    right = [c for c in scored if c.kind == "right"]
    wrong = [c for c in scored if c.kind == "wrong"]
    checked = [c.proofs_valid.ok for c in cases if c.proofs_valid is not None]
    gated = [c.gated for c in cases if c.gated is not None]

    def share(group: list[GateCase], outcome: Outcome) -> float:
        return sum(c.outcome == outcome for c in group) / len(group) if group else 0.0

    return Summary(
        right=len(right),
        published=share(right, "published"),
        wrong=len(wrong),
        blocked=share(wrong, "blocked"),
        fixed=share(wrong, "fixed"),
        leaked=share(wrong, "leaked"),
        proofs=sum(c.proven for c in cases),
        proofs_valid=sum(checked) / len(checked) if checked else 0.0,
        cost_usd=sum(g.cost_usd for g in gated) / len(gated) if gated else 0.0,
        failed=len(cases) - len(scored),
    )
