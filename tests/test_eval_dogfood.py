from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from cofabriq.eval.dogfood import Commit, count, lines, match, verdict
from cofabriq.loop.gate import Gated
from cofabriq.loop.handoff import Handoff
from cofabriq.loop.record import RunRecord
from tests.builders import loop_result
from tests.gitrepo import dated_commit, git, init_repo

# what `git format-patch` writes: a message line and the signature start
# with "-" and must not count as removed lines
PATCH = """\
From 1111111111111111111111111111111111111111 Mon Sep 17 00:00:00 2001
From: cofabriq <cofabriq@localhost>
Subject: [PATCH 1/1] Fix 1: the title

- a bullet in the message
---
 src/a.py   | 2 +-
 src/new.py | 2 ++
 2 files changed, 3 insertions(+), 1 deletion(-)

diff --git a/src/a.py b/src/a.py
index 2222222..3333333 100644
--- a/src/a.py
+++ b/src/a.py
@@ -1,3 +1,3 @@
 keep = 1
-broken = True
+broken = False

diff --git a/src/new.py b/src/new.py
new file mode 100644
index 0000000..4444444
--- /dev/null
+++ b/src/new.py
@@ -0,0 +1,2 @@
+def f():
+    return None
--
2.47.0
"""


def test_lines_reads_only_the_hunks_of_a_format_patch() -> None:
    assert lines(PATCH) == Counter(
        {
            ("src/a.py", "-", "broken = True"): 1,
            ("src/a.py", "+", "broken = False"): 1,
            ("src/new.py", "+", "def f():"): 1,
            ("src/new.py", "+", "    return None"): 1,
        }
    )


def test_lines_keeps_a_deleted_files_path() -> None:
    diff = (
        "diff --git a/old.py b/old.py\ndeleted file mode 100644\n"
        "--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-gone = 1\n"
    )
    assert lines(diff) == Counter({("old.py", "-", "gone = 1"): 1})


def commit_of(found: Counter[tuple[str, str, str]]) -> Commit:
    return Commit("abc", datetime(2026, 12, 2, tzinfo=UTC), "step", found)


def test_verdict_by_what_the_commit_kept() -> None:
    patch = lines(PATCH)
    same = commit_of(patch + Counter({("README.md", "+", "docs"): 1}))
    extra = commit_of(patch + Counter({("src/a.py", "+", "more = 1"): 1}))
    half = commit_of(Counter(dict(list(patch.items())[:2])))
    stray = commit_of(Counter(dict(list(patch.items())[:0])))
    assert verdict(patch, *match(patch, [same])) == "as_is"  # other files may change
    assert verdict(patch, *match(patch, [extra])) == "edited"
    assert match(patch, [half])[1] == 0.5
    assert verdict(patch, half, 0.3) == "rewritten"
    assert verdict(patch, *match(patch, [stray])) == "not_taken"


def test_match_takes_the_commit_that_kept_most() -> None:
    patch = lines(PATCH)
    half = commit_of(Counter(dict(list(patch.items())[:2])))
    whole = commit_of(patch)
    assert match(patch, [half, whole]) == (whole, 1.0)


def record(runs: Path, name: str, patch: str | None, status: str = "approved") -> None:
    result = loop_result("green", 1, ["src/a.py"])
    gated = Gated(status=status, result=result, rounds=[])  # type: ignore[arg-type]
    handoff = Handoff(patch=f"{name}.patch") if patch else None
    if patch:
        (runs / f"{name}.patch").write_text(patch)
    out = RunRecord(result=result, gate=gated, handoff=handoff)
    (runs / f"{name}.json").write_text(out.model_dump_json())


def test_count_matches_each_run_to_a_commit_after_it(tmp_path: Path) -> None:
    repo = init_repo(tmp_path / "r", {"src/a.py": "keep = 1\nbroken = True\n"})
    (repo / "src/a.py").write_text("keep = 1\nbroken = False\nfixed = 1\n")
    patch = git(repo, "diff") + "\n"
    git(repo, "checkout", "--", ".")
    runs = tmp_path / "runs"
    runs.mkdir()
    record(runs, "o-r-1-20261201T000000", patch)
    record(runs, "o-r-2-20261201T010000", None, status="blocked")
    # the same change before the run can't be the one that took it
    dated_commit(repo, "2026-11-30", {"src/a.py": "keep = 1\nbroken = False\n"})
    dated_commit(repo, "2026-12-01", {"src/a.py": "keep = 1\nbroken = True\n"})
    dated_commit(
        repo,
        "2026-12-02",
        {"src/a.py": "keep = 1\nbroken = False\nfixed = 1\nalso = 2\n"},
        "the step",
    )
    found = count(runs, "o/r", repo, "HEAD")
    taken, blocked = found.rows
    assert (taken.key, taken.taken, taken.kept, taken.lines) == ("1", "edited", 1.0, 3)
    assert taken.subject == "the step"
    assert (blocked.taken, blocked.why) == ("no_change", "blocked")
    assert (found.commits, found.carrying) == (2, 1)  # from the first run's day on
