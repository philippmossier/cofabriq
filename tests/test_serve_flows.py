from pathlib import Path
from typing import Literal, NoReturn

from fastapi.testclient import TestClient

from cofabriq.loop.graph import (
    FlowRunner,
    FlowState,
    FlowStatus,
    GateAnswer,
    Stage,
    compiled,
    invoke,
)
from cofabriq.loop.run import Progress
from cofabriq.serve import _phase, build  # pyright: ignore[reportPrivateUsage]
from cofabriq.service import NotConfigured
from tests.builders import REPO, gated, issue, loop_result, refined
from tests.fakes import EditingAgent, deps

THREAD = f"{REPO}#3"
UI = "http://127.0.0.1:8765"


class FakeRunner(FlowRunner):
    """One flow waiting at the plan gate; answers are recorded, not run."""

    def __init__(self) -> None:
        super().__init__("", lambda repo, spent: None)  # pyright: ignore[reportArgumentType]
        self.answers: list[tuple[str, bool, str]] = []
        self.waiting: bool = True

    def threads(self) -> list[str]:
        return [THREAD]

    def status(self, thread: str) -> FlowStatus | None:
        if thread != THREAD:
            return None
        state = FlowState(issue=issue(3, title="Broken", body="It breaks"), route="bug")
        return FlowStatus(
            thread=thread, state=state, waiting="plan" if self.waiting else None
        )

    def answer(self, thread: str, answer: GateAnswer) -> bool:
        if not self.waiting:
            return False
        self.answers.append((thread, answer.approve, answer.reason))
        return True


def client(tmp_path: Path, runner: FakeRunner, token: str | None = "t0k") -> TestClient:
    app = build(
        tmp_path, tmp_path, tmp_path, None, port=8765, write_token=token, flows=runner
    )
    return TestClient(app, base_url=UI)


def answer(c: TestClient, **headers: str) -> int:
    base = {"origin": UI, "authorization": "Bearer t0k"}
    url = f"/api/flows/{REPO}/3/answer"
    return c.post(url, json={"approve": True}, headers=base | headers).status_code


def test_a_target_not_set_up_takes_no_page_down(tmp_path: Path, pg_dsn: str) -> None:
    # a real runner: before, `status` built a target's deps on every poll,
    # and one unproven own repo made GET /api/flows a 500 for all of them
    with compiled(deps(tmp_path, EditingAgent(), []), pg_dsn) as graph:
        invoke(graph, FlowState(issue=issue(3), route="bug"), THREAD)  # waits

    def not_set_up(*_: object) -> NoReturn:
        raise NotConfigured(f"{REPO}: not checked yet: uv run cofabriq repo check")

    runner = FlowRunner(pg_dsn, not_set_up, prepare=not_set_up)
    app = build(
        tmp_path, tmp_path, tmp_path, None, port=8765, write_token="t0k", flows=runner
    )
    c = TestClient(app, base_url=UI)

    (f,) = c.get("/api/flows").json()
    assert (f["number"], f["waiting"]) == (3, "plan")
    headers = {"origin": UI, "authorization": "Bearer t0k"}
    url = f"/api/flows/{REPO}/4/start"
    got = c.post(url, json={"route": "bug"}, headers=headers)
    assert got.status_code == 503 and "repo check" in got.json()["detail"]


def test_flows_are_listed_and_shown(tmp_path: Path) -> None:
    c = client(tmp_path, FakeRunner())
    (f,) = c.get("/api/flows").json()
    assert (f["number"], f["waiting"], f["outcome"]) == (3, "plan", "waiting")
    assert f["phase"] == "plan"  # where the stepper puts it
    view = c.get(f"/api/flows/{REPO}/3").json()
    assert view["title"] == "Broken" and view["criteria"] == []
    assert view["body"] == "It breaks"  # the issue next to the spec
    assert c.get(f"/api/flows/{REPO}/9").status_code == 404
    assert c.get("/api/flows/..%2F..%2Fetc/x/3").status_code == 404


def at(
    stage: Stage,
    waiting: Literal["plan", "test"] | None = None,
    running: bool = False,
    **state: object,
) -> str:
    """The phase of a flow whose checkpoint finished `stage`."""
    st = FlowState(issue=issue(3), route="bug", stage=stage, refined=refined("bug"))
    status = FlowStatus(
        thread=THREAD,
        state=st.model_copy(update=state),
        waiting=waiting,
        running=running,
    )
    return _phase(status)


def test_the_phase_is_where_it_runs_waits_or_ended() -> None:
    progress = Progress(repo=REPO, number=3, commit="c")
    green, red = loop_result("green", 1, []), loop_result("escalated", 3, [])
    blocked = gated("x").model_copy(update={"status": "blocked"})

    assert at("refined", refined=None, running=True) == "spec"
    assert at("failed", refined=None) == "spec"  # refine failed
    assert at("failed") == "spec"  # not ready after refine
    assert at("refined", waiting="plan") == "plan"
    assert at("rejected") == "plan"
    assert at("approved", running=True) == "test"
    assert at("failed", progress=progress) == "test"  # no repro, setup failed
    assert at("tested", waiting="test", progress=progress) == "test_gate"
    assert at("rejected", progress=progress) == "test_gate"
    assert at("tested", running=True, progress=progress) == "build"
    assert at("built", result=red) == "build"
    assert at("built", running=True, result=green) == "review"
    assert at("reviewed", result=green, gated=blocked) == "review"
    assert at("reviewed", result=green, gated=gated("x")) == "done"


def test_an_answer_needs_the_token_and_a_waiting_gate(tmp_path: Path) -> None:
    runner = FakeRunner()
    c = client(tmp_path, runner)
    assert answer(c, authorization="Bearer wrong") == 401
    assert answer(c, origin="https://evil.example") == 403
    assert answer(c) == 200 and runner.answers == [(THREAD, True, "")]
    url = f"/api/flows/{REPO}/3/answer"
    headers = {"origin": UI, "authorization": "Bearer t0k"}
    c.post(url, json={"approve": False, "reason": "wrong file"}, headers=headers)
    assert runner.answers[-1] == (THREAD, False, "wrong file")
    runner.waiting = False
    assert answer(c) == 409


def test_without_a_token_the_gate_is_read_only(tmp_path: Path) -> None:
    c = client(tmp_path, FakeRunner(), token=None)
    assert c.get("/api/flows").status_code == 200
    assert answer(c) == 405
