"""Intervals and base rates in the eval outputs, and the frozen case lists."""

import json
from pathlib import Path

import pytest

from cofabriq.eval.gate import added_files
from cofabriq.eval.loop import Judged, judge_extra
from cofabriq.eval.review import CaseSet, freeze, frozen_cases, newest_runs
from cofabriq.eval.stats import precision_at, rate, share, wilson
from cofabriq.loop.run import CheckResult
from tests.builders import AGENT_RULES, loop_result, spec
from tests.fakes import HostSandbox


def test_wilson_is_honest_at_the_edges() -> None:
    # the review's numbers: a perfect small sample still allows 0.72
    assert rate(10, 10) == "10/10 [0.72, 1.00]"
    assert rate(5, 6) == "5/6 [0.44, 0.97]"
    assert rate(0, 8) == "0/8 [0.00, 0.32]"
    assert wilson(0, 0) == (0.0, 1.0)
    assert share(0.8, 10) == rate(8, 10)


def test_precision_at_the_base_rate() -> None:
    # readiness at 0.9: recall 0.37, false alarms 0.10, 23% need info
    assert precision_at(0.23, 0.37, 0.10) == pytest.approx(0.52, abs=0.01)
    assert precision_at(0.5, 0.4, 0.1) == pytest.approx(0.8)  # balanced
    assert precision_at(0.2, 0.0, 0.0) == 0.0


def test_added_files_come_back_whole() -> None:
    diff = (
        "diff --git a/src/a.ts b/src/a.ts\nindex 1..2 100644\n--- a/src/a.ts\n"
        "+++ b/src/a.ts\n@@ -1 +1 @@\n-bug\n+fixed\n"
        "diff --git a/src/p.test.ts b/src/p.test.ts\nnew file mode 100644\n"
        "index 0..3\n--- /dev/null\n+++ b/src/p.test.ts\n@@ -0,0 +1,2 @@\n"
        "+it('a', () => {});\n+// end\n"
    )
    assert added_files(diff) == {"src/p.test.ts": "it('a', () => {});\n// end\n"}


def test_a_known_hole_judges_and_the_tree_comes_back(tmp_path: Path) -> None:
    tree = tmp_path / "w"
    (tree / "src").mkdir(parents=True)
    (tree / "src/a.test.sh").write_text("exit 0\n")  # the agent's own test
    holes = {"src/a.test.sh": "exit 1\n", "src/hole.test.sh": "exit 0\n"}

    got = judge_extra(tree, AGENT_RULES, holes, HostSandbox())

    assert not got.ok  # the hole sharing the agent's path is red
    assert (tree / "src/a.test.sh").read_text() == "exit 0\n"
    assert not (tree / "src/hole.test.sh").exists()


def _store(runs: Path, name: str, **by_key: Judged) -> None:
    data = {k: j.model_dump(mode="json") for k, j in by_key.items()}
    (runs / name).write_text(json.dumps(data))


def test_a_frozen_list_replays_exactly_its_runs(tmp_path: Path) -> None:
    s = spec("src/a.ts")
    green = loop_result("green", 1, ["src/a.ts"]).model_copy(update={"spec": s})
    ok = CheckResult(name="judge", ok=True, seconds=1, output="")
    right = Judged(result=green, judge=ok)
    _store(tmp_path, "eval-20261101T100000.json", bug=right)
    caseset = freeze(tmp_path, "o/r", {})
    assert [(c.key, c.kind, c.run) for c in caseset.cases] == [
        ("bug", "right", "eval-20261101T100000.json")
    ]
    # a newer run of the same bug doesn't slip into the frozen list
    _store(tmp_path, "eval-20261102T100000.json", bug=right)
    again = CaseSet.model_validate_json(caseset.model_dump_json())
    [(key, kind, judged)] = frozen_cases(again, tmp_path, {})
    assert (key, kind, judged.result.spec) == ("bug", "right", s)
    # only runs from a stamp on: the set measured after a change
    assert newest_runs(tmp_path, "eval", since="20261102T000000")["bug"][0] == (
        "eval-20261102T100000.json"
    )
    assert newest_runs(tmp_path, "eval", since="20261103T000000") == {}
    # a run whose spec isn't the frozen one is refused
    other = right.model_copy(
        update={"result": green.model_copy(update={"spec": spec("src/b.ts")})}
    )
    _store(tmp_path, "eval-20261101T100000.json", bug=other)
    with pytest.raises(ValueError, match="spec changed"):
        frozen_cases(again, tmp_path, {})
