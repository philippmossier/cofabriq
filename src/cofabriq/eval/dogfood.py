"""The dogfood count (0.10): of the changes cofabriq handed back on a repo,
how many reached its base branch, and how much of each survived there.

Counted from the run records, not from authorship: the dev squashes the
handoff commits into a step commit of their own, so `main` says nothing
about who built it. Each run's patch is matched line by line against the
branch's commits after the run: the commit keeping most of its lines took
it. Free: run records and git only."""

import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ValidationError

from cofabriq.files import STAMP
from cofabriq.git import git
from cofabriq.loop.record import RunRecord
from cofabriq.targets import repo_slug

type Taken = Literal["as_is", "edited", "rewritten", "not_taken", "no_change"]

EDITED = 0.5  # at least this share of cofabriq's lines kept: edited, else rewritten
# below it the best commit only shares stray lines (`return None`, `)`):
# commits that didn't take a run kept at most 0.08 of L4's and L5's lines
FLOOR = 0.2

type Line = tuple[str, str, str]  # path, "+" or "-", the line

_STAMPED = re.compile(r"-(\d{8}T\d{6})\.json$")
_HUNK = re.compile(r"@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")


def lines(diff: str) -> Counter[Line]:
    """Every added and removed non-blank line of a unified diff or a
    format-patch file, per file: a multiset, so a line added twice counts
    twice. A hunk is read for as many lines as its header says, so a
    commit message or the patch's `-- ` signature is never taken for one."""
    found: Counter[Line] = Counter()
    path = ""
    old = new = 0  # the hunk's lines still to come
    for line in diff.splitlines():
        if old > 0 or new > 0:
            sign = line[:1]
            if sign == "\\":
                continue  # "\ No newline at end of file"
            if sign != "+":
                old -= 1  # removed or context
            if sign != "-":
                new -= 1  # added or context
            if sign in ("+", "-") and line[1:].strip():
                found[(path, sign, line[1:])] += 1
        elif line.startswith(("--- a/", "+++ b/")):
            path = line[6:]  # a new file has only +++ b/, a deleted one --- a/
        elif hunk := _HUNK.match(line):
            old, new = int(hunk.group(1) or 1), int(hunk.group(2) or 1)
    return found


@dataclass(frozen=True)
class Commit:
    sha: str
    at: datetime
    subject: str
    lines: Counter[Line]


def commits(clone: Path, branch: str, since: datetime) -> list[Commit]:
    """The branch's commits from `since` on (committer date: a squash is
    dated when it is made), oldest first, merges left out."""
    log = git(
        clone,
        "log",
        "--no-merges",
        "--reverse",
        "--format=%H%x00%cI%x00%s",
        f"--since={since.isoformat()}",
        "--end-of-options",
        branch,
        "--",
    )
    found: list[Commit] = []
    for entry in log.splitlines():
        sha, at, subject = entry.split("\0", 2)
        diff = git(clone, "show", "--format=", "--no-color", "--no-ext-diff", sha)
        found.append(Commit(sha, datetime.fromisoformat(at), subject, lines(diff)))
    return found


def match(patch: Counter[Line], after: list[Commit]) -> tuple[Commit | None, float]:
    """The commit that kept most of the patch's lines, and that share; the
    earliest one on a tie."""
    total = patch.total()
    best: Commit | None = None
    kept = 0.0
    for commit in after:
        share = (patch & commit.lines).total() / total if total else 0.0
        if share > kept:
            best, kept = commit, share
    return best, kept


def verdict(patch: Counter[Line], commit: Commit | None, kept: float) -> Taken:
    """As is: the commit changes the patch's files exactly as the patch
    does (other files may change too). Edited or rewritten: by the share
    kept."""
    if commit is None or kept < FLOOR:
        return "not_taken"
    files = {path for path, _, _ in patch}
    inside = Counter({k: n for k, n in commit.lines.items() if k[0] in files})
    if inside == patch:
        return "as_is"
    return "edited" if kept >= EDITED else "rewritten"


class Row(BaseModel):
    key: str  # the ticket: 51, L3
    title: str
    run: str  # the record's file name in data/runs
    at: datetime
    taken: Taken
    why: str = ""  # no_change: how the run ended
    commit: str = ""  # the commit that took it
    subject: str = ""
    kept: float = 0.0  # share of the patch's lines in that commit
    lines: int = 0  # the patch's lines (added and removed, non-blank)


class Count(BaseModel):
    repo: str
    branch: str
    rows: list[Row]
    commits: int  # the branch's commits since the first run, merges left out
    carrying: int  # of them, the ones that took a run's change

    def taken(self, kind: Taken) -> int:
        return sum(r.taken == kind for r in self.rows)


def runs(runs_dir: Path, repo: str) -> list[tuple[Path, datetime, RunRecord]]:
    """The repo's run records, oldest first; a record in an older stored
    shape is left out."""
    found: list[tuple[Path, datetime, RunRecord]] = []
    for path in sorted(runs_dir.glob(f"{repo_slug(repo)}-*.json")):
        stamped = _STAMPED.search(path.name)
        if stamped is None:
            continue
        try:
            record = RunRecord.model_validate_json(path.read_text("utf-8"))
        except ValidationError:
            continue
        if record.result.repo != repo:
            continue  # another repo whose slug starts the same
        at = datetime.strptime(stamped.group(1), STAMP).replace(tzinfo=UTC)
        found.append((path, at, record))
    return found


def _ended(record: RunRecord) -> str:
    if record.handoff and record.handoff.error:
        return f"handoff failed: {record.handoff.error}"
    return record.gate.status if record.gate else record.result.status


def count(runs_dir: Path, repo: str, clone: Path, branch: str) -> Count:
    found = runs(runs_dir, repo)
    history = commits(clone, branch, found[0][1]) if found else []
    rows: list[Row] = []
    for path, at, record in found:
        result = record.result
        row = Row(
            key=result.key,
            title=record.draft.title if record.draft else "",
            run=path.name,
            at=at,
            taken="no_change",
        )
        handoff = record.handoff
        if handoff is None or not handoff.patch:
            rows.append(row.model_copy(update={"why": _ended(record)}))
            continue
        patch = lines((runs_dir / handoff.patch).read_text("utf-8"))
        commit, kept = match(patch, [c for c in history if c.at >= at])
        taken = verdict(patch, commit, kept)
        update: dict[str, object] = {"taken": taken, "lines": patch.total()}
        if commit is not None and taken != "not_taken":
            update |= {"commit": commit.sha[:7], "subject": commit.subject}
            update["kept"] = round(kept, 3)
        rows.append(row.model_copy(update=update))
    carrying = len({r.commit for r in rows if r.commit})
    return Count(
        repo=repo, branch=branch, rows=rows, commits=len(history), carrying=carrying
    )
