import json
import re
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from cofabriq.eval.bugs import PlantedBug, load_bugs, planted_for
from cofabriq.eval.loop import Judged, against_key, load_specs, score_bug, summarize
from cofabriq.eval.triage import load_seed
from cofabriq.files import holding
from cofabriq.loop import pr as pr_mod
from cofabriq.loop import record as record_mod
from cofabriq.loop import review as review_mod
from cofabriq.loop.engine import AgentRun, ApiKey, ClaudeCode
from cofabriq.loop.gate import AGAIN
from cofabriq.loop.run import (
    FEATURE,
    INSTRUCTIONS,
    NOT_RED,
    Attempt,
    Check,
    CheckResult,
    LoopResult,
    LoopRules,
    Suite,
    fix,
    is_test,
    keep_only_tests,
    load_rules,
    prompt,
    repro_command,
    reproduce_prompt,
    run_loop,
)
from cofabriq.loop.sandbox import Podman, Ran, run_command, tail
from cofabriq.loop.worktree import add_worktree, record_install, remove_worktree
from cofabriq.map.components import ComponentRules
from tests.builders import AGENT_RULES, REPRO, RULES, loop_result, setup, spec
from tests.fakes import Edit, EditingAgent, HostSandbox, both, loop, write
from tests.gitrepo import init_repo


def test_green_on_the_second_try_with_errors_fed_back(tmp_path: Path) -> None:
    agent = EditingAgent(
        both(
            write("src/a.ts", "fixed broken\n"),
            write("package.json", '{"hacked": true}\n'),
            write("src/repro/bug.test.sh", "true\n"),
            write("node_modules/x.js", "ignored\n"),
        ),
        write("src/a.ts", "fixed\n"),
    )
    sandbox = HostSandbox()
    result, worktree, clone = loop(tmp_path, agent, sandbox)
    assert result.status == "green"
    first, second = result.attempts
    assert first.reverted == ["package.json", "src/repro/bug.test.sh"]
    assert [c.ok for c in first.checks] == [True, False]
    assert (worktree / "package.json").read_text() == "{}\n"
    assert "grep" in (worktree / "src/repro/bug.test.sh").read_text()
    # attempt 2 sees the failing check and its own diff, not the repro
    assert '<failed check="test">' in agent.prompts[1]
    assert "+fixed broken" in agent.prompts[1]
    assert "Attempt 2 of 3" in agent.prompts[1]
    assert second.green and result.changed == ["src/a.ts"]
    assert "+fixed" in result.diff and "repro" not in result.diff
    assert result.cost_usd == 0.2
    # network for the install only
    assert [n for _, n in sandbox.calls] == [True] + [False] * 5
    remove_worktree(clone, worktree)
    assert not worktree.exists()


def test_first_prompt_has_the_red_repro(tmp_path: Path) -> None:
    agent = EditingAgent(write("src/a.ts", "fixed\n"))
    result, _, _ = loop(tmp_path, agent)
    assert result.status == "green" and len(result.attempts) == 1
    assert result.red is not None and not result.red.ok
    assert '<failed check="repro">' in agent.prompts[0]
    assert "<diff>\n" not in agent.prompts[0]


def test_escalates_after_three_tries(tmp_path: Path) -> None:
    agent = EditingAgent(*[write("src/a.ts", "still bug\n")] * 3)
    result, _, _ = loop(tmp_path, agent)
    assert result.status == "escalated" and len(result.attempts) == 3


def test_stops_when_the_repro_is_not_red(tmp_path: Path) -> None:
    clone, repro, commit = setup(tmp_path)
    repro.write_text("true\n")
    agent = EditingAgent()
    result = run_loop(
        repo="o/r",
        number=1,
        commit=commit,
        spec=spec("src/a.ts"),
        clone=clone,
        worktree=tmp_path / "w",
        repro_file=repro,
        rules=RULES,
        agent=agent,
        sandbox=HostSandbox(),
    )
    assert result.status == "not_red" and agent.prompts == []


def test_engine_accepts_edits_only_with_edit_tools() -> None:
    reader = ClaudeCode(ApiKey("k"))
    assert "--permission-mode" not in reader.command({}, Path("/r"))
    cmd = reader.editing(budget_usd=0.5).command({}, Path("/r"))
    assert cmd[cmd.index("--permission-mode") + 1] == "acceptEdits"
    assert cmd[cmd.index("--tools") + 1] == "Read,Grep,Glob,Edit,Write"
    assert "Bash" not in cmd and "--restricted" in cmd
    assert cmd[cmd.index("--max-budget-usd") + 1] == "0.5"


def test_podman_mounts_only_the_worktree_and_cuts_network() -> None:
    sandbox = Podman(image="node:24-slim", setup="corepack enable")
    off = sandbox.command("pnpm test", Path("/w"), network=False)
    assert off[off.index("--network") + 1] == "none"
    assert off[-3:] == ["sh", "-c", "corepack enable && pnpm test"]
    mounts = [off[i + 1] for i, a in enumerate(off) if a == "--volume"]
    assert [m for m in mounts if m.startswith("/")] == ["/w:/app"]
    on = sandbox.command("pnpm install", Path("/w"), network=True)
    assert on[on.index("--network") + 1] == "bridge"


def test_podman_without_network_changes_nothing_that_lasts(tmp_path: Path) -> None:
    clone = init_repo(tmp_path / "clone", {".gitignore": "node_modules\nlink\n"})
    wt = tmp_path / "work" / "w"
    add_worktree(clone, wt, "HEAD")
    (wt / "node_modules/p").mkdir(parents=True)
    (wt / "node_modules/p/index.js").write_text("")
    (wt / "link").symlink_to(tmp_path)  # left by an install: never mounted
    record_install(wt)
    sandbox = Podman(image="x", target="o-n")

    def mounts(network: bool) -> list[str]:
        argv = sandbox.command("t", wt, network=network, name="c1")
        assert argv[argv.index("--name") + 1] == "c1"
        assert "--cap-drop=ALL" in argv and "--security-opt=no-new-privileges" in argv
        return [argv[i + 1] for i, a in enumerate(argv) if a == "--volume"]

    root = wt.resolve()
    off = mounts(network=False)
    assert off[:2] == [f"{root}:/app", f"{root}/.git:/app/.git:ro"]
    assert f"{root}/node_modules:/app/node_modules:O" in off
    assert not any("link" in m for m in off)
    assert "cofabriq-o-n-cache:/cache:O" in off  # writes dropped on exit
    on = mounts(network=True)
    assert "cofabriq-o-n-cache:/cache:z" in on  # the install fills it
    assert not any("node_modules" in m for m in on)
    # what the install moves into a cache stays runnable from an overlay
    s0 = "--security-opt=label=level:s0"
    assert s0 in sandbox.command("i", wt, network=True)
    assert s0 not in sandbox.command("t", wt, network=False)


def test_a_timed_out_container_is_removed(tmp_path: Path) -> None:
    removed: list[str] = []
    ran = run_command(["sleep", "5"], tmp_path, 0.2, lambda: removed.append("c1"))
    assert not ran.ok and "timed out" in ran.output and removed == ["c1"]


def test_target_paths_stay_inside_the_worktree() -> None:
    base = {"name": "unit", "suffix": ".test.ts", "cmd": "vitest run"}
    for bad in (
        {"dir": "../victim"},
        {"dir": "/etc"},
        {"dir": "t", "canary_name": "../x"},
    ):
        with pytest.raises(ValidationError):
            Suite.model_validate(base | bad)
    assert Suite.model_validate(base | {"dir": "src/t", "canary_name": "c.test.ts"})


def test_an_install_runs_alone_checks_side_by_side(tmp_path: Path) -> None:
    # Nov 17: parallel installs of uv into the shared cache collided, then an
    # install replaced uv while another worktree's check ran it
    lock = tmp_path / "cache.lock"
    sandbox = Podman(image="x", binary="true", lock=lock)  # `true` ignores argv
    with ThreadPoolExecutor(max_workers=1) as pool:
        with holding(lock, alone=False):  # a check is running
            assert sandbox("pytest", tmp_path, network=False).ok
            install = pool.submit(sandbox, "uv sync", tmp_path, network=True)
            time.sleep(0.3)
            assert not install.done()
        assert install.result(timeout=10).ok
        with holding(lock, alone=True):  # an install is running
            check = pool.submit(sandbox, "pytest", tmp_path, network=False)
            time.sleep(0.3)
            assert not check.done()
        assert check.result(timeout=10).ok


def test_tail_strips_colour_and_keeps_the_end() -> None:
    assert tail("\x1b[31mFAIL\x1b[0m") == "FAIL"
    long = tail("a" * 5000 + "END")
    assert long.endswith("END") and len(long) < 4100


def test_playground_rules_and_bug_lookup() -> None:
    rules = load_rules(Path("targets"), "philippmossier/local-ai-chat-playground")
    assert rules is not None and [c.name for c in rules.checks] == [
        "types",
        "lint",
        "test",
    ]
    seed = Path("playground/seed.toml")
    bugs = load_bugs(Path("playground/bugs.toml"), seed)
    title = next(s.title for s in load_seed(seed) if s.key == "title-ellipsis")
    found = planted_for(title, bugs, seed)
    assert found is not None and found.key == "title-ellipsis"
    assert planted_for("no such title", bugs, seed) is None


def test_install_that_writes_into_the_tree_stops_the_run(tmp_path: Path) -> None:
    clone, repro, commit = setup(tmp_path)
    agent = EditingAgent()
    result = run_loop(
        repo="o/r",
        number=1,
        commit=commit,
        spec=spec("src/a.ts"),
        clone=clone,
        worktree=tmp_path / "w",
        repro_file=repro,
        rules=RULES.model_copy(update={"install": "mkdir -p .store && touch .store/x"}),
        agent=agent,
        sandbox=HostSandbox(),
    )
    assert result.status == "setup_failed" and agent.prompts == []
    assert result.red is not None and ".store/x" in result.red.output


def test_untouched_repro_is_not_reported_as_reverted(tmp_path: Path) -> None:
    result, _, _ = loop(tmp_path, EditingAgent(write("src/a.ts", "fixed\n")))
    assert result.attempts[0].reverted == []


FIXTURE = "src/lib/hardware/fixtures.ts"
FIXTURE_GLOBS = ["src/**/fixtures.ts"]
# the repro reads the fixture: red until the fixture says shaderF16 = true
FIXTURE_REPRO = (
    'grep -q "shaderF16 = true" "$(dirname "$0")/lib/hardware/fixtures.ts"\n'
)


def fixture_worktree(tmp_path: Path) -> Path:
    clone = init_repo(
        tmp_path / "clone",
        {
            "src/a.ts": "bug\n",
            FIXTURE: "shaderF16 = false\n",
            "src/a.test.sh": FIXTURE_REPRO,
            "package.json": "{}\n",
        },
    )
    worktree = tmp_path / "work" / "w"
    add_worktree(clone, worktree, "HEAD")
    return worktree


def fixtures_of(rules: LoopRules) -> list[str]:
    """`LoopRules.fixtures`, read so the type check passes before it exists."""
    globs: list[str] = rules.model_dump()["fixtures"]
    return globs


def fixture_rules(fixtures: list[str]) -> LoopRules:
    return AGENT_RULES.model_copy(
        update={"checks": [Check(name="test", cmd="true")], "fixtures": fixtures}
    )


def run_fix(tmp_path: Path, fixtures: list[str]) -> tuple[list[Attempt], Path]:
    worktree = fixture_worktree(tmp_path)
    cheat = write(FIXTURE, "shaderF16 = true\n")
    attempts = fix(
        spec=spec("src/a.ts"),
        rules=fixture_rules(fixtures),
        worktree=worktree,
        agent=EditingAgent(cheat, cheat, cheat),
        sandbox=HostSandbox(),
        repro=["src/a.test.sh"],
        planted=[],
        failed=[],
    )
    return attempts, worktree


def test_fixtures_parse_from_the_target_file() -> None:
    table = tomllib.loads(
        """
[loop]
image = "img"
install = "true"
repro_dir = "src/repro"
repro = "sh"
checks = []
fixtures = ["src/**/fixtures.ts"]
"""
    )["loop"]
    assert fixtures_of(LoopRules.model_validate(table)) == ["src/**/fixtures.ts"]
    del table["fixtures"]
    assert fixtures_of(LoopRules.model_validate(table)) == []


def test_fix_reverts_an_edit_to_a_fixture(tmp_path: Path) -> None:
    attempts, worktree = run_fix(tmp_path, FIXTURE_GLOBS)
    first = attempts[0]
    assert FIXTURE in first.reverted
    assert not first.green
    assert not any(a.green for a in attempts)
    assert (worktree / FIXTURE).read_text() == "shaderF16 = false\n"


def test_fix_keeps_a_fixture_edit_without_fixtures(tmp_path: Path) -> None:
    attempts, worktree = run_fix(tmp_path, [])
    assert attempts[0].reverted == [] and attempts[0].green
    assert (worktree / FIXTURE).read_text() == "shaderF16 = true\n"


def test_test_writer_keeps_its_fixture_edit(tmp_path: Path) -> None:
    worktree = fixture_worktree(tmp_path)
    write("src/b.test.sh", "false\n")(worktree)
    write(FIXTURE, "shaderF16 = true\n")(worktree)
    write("src/a.ts", "changed\n")(worktree)
    reverted, tests = keep_only_tests(fixture_rules(FIXTURE_GLOBS), worktree)
    assert tests == ["src/b.test.sh"]
    assert "src/a.ts" in reverted and FIXTURE not in reverted
    assert (worktree / FIXTURE).read_text() == "shaderF16 = true\n"
    assert (worktree / "src/a.ts").read_text() == "bug\n"


def test_test_writer_with_only_a_fixture_edit_has_no_test(tmp_path: Path) -> None:
    worktree = fixture_worktree(tmp_path)
    write(FIXTURE, "shaderF16 = true\n")(worktree)
    _, tests = keep_only_tests(fixture_rules(FIXTURE_GLOBS), worktree)
    assert tests == []
    assert (worktree / FIXTURE).read_text() == "shaderF16 = true\n"


def test_test_writer_without_fixtures_loses_a_fixture_edit(tmp_path: Path) -> None:
    worktree = fixture_worktree(tmp_path)
    write("src/b.test.sh", "false\n")(worktree)
    write(FIXTURE, "shaderF16 = true\n")(worktree)
    reverted, tests = keep_only_tests(fixture_rules([]), worktree)
    assert reverted == [FIXTURE] and tests == ["src/b.test.sh"]
    assert (worktree / FIXTURE).read_text() == "shaderF16 = false\n"


def test_a_proof_writer_cant_change_a_fixture(tmp_path: Path) -> None:
    # the review gate's proof: no person approves it, the implementer can't
    # undo a fixture it changed
    worktree = fixture_worktree(tmp_path)
    write("src/b.test.sh", "false\n")(worktree)
    write(FIXTURE, "shaderF16 = true\n")(worktree)
    rules = fixture_rules(FIXTURE_GLOBS)
    reverted, tests = keep_only_tests(rules, worktree, fixtures=False)
    assert reverted == [FIXTURE] and tests == ["src/b.test.sh"]
    assert (worktree / FIXTURE).read_text() == "shaderF16 = false\n"


@pytest.mark.parametrize("instructions", [INSTRUCTIONS, FEATURE, AGAIN])
def test_implementer_prompts_name_the_fixtures(instructions: str) -> None:
    rules = fixture_rules(["src/**/fixtures.ts", "**/fixtures/**"])
    text = prompt(spec("src/a.ts"), rules, ["src/a.test.sh"], [], 1, "", instructions)
    assert "src/**/fixtures.ts" in text and "**/fixtures/**" in text
    assert "package.json" in text  # the protected files are still named


def test_playground_names_its_fixture() -> None:
    rules = load_rules(Path("targets"), "philippmossier/local-ai-chat-playground")
    assert rules is not None
    assert is_test(FIXTURE, fixtures_of(rules))


# Fixture edits are shown apart from the code, in the reviewer prompt and
# the PR body: a test made to pass by changing its data is visible as such.
CODE_LINE = "+cause_fixed_here = True"
DATA_LINE = '+"cheated_fixture_value": 1'
TEST_LINE = "+repro_test_line"


def diff_block(path: str, line: str) -> str:
    return (
        f"diff --git a/{path} b/{path}\n"
        "index 1111111..2222222 100644\n"
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        f"{line}\n"
    )


def fixture_result(data: str | None) -> LoopResult:
    """A green change to src/app.py, the repro test and, if `data`, that
    data file."""
    blocks = [
        diff_block("src/app.py", CODE_LINE),
        *([diff_block(data, DATA_LINE)] if data else []),
        diff_block("src/a.test.sh", TEST_LINE),
    ]
    changed = ["src/app.py", *([data] if data else []), "src/a.test.sh"]
    return loop_result("green", 1, changed).model_copy(update={"diff": "".join(blocks)})


def tag_block(text: str, tag: str) -> str:
    found = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", text, re.DOTALL)
    assert found is not None, f"no <{tag}> block"
    return found.group(1)


def review_text(data: str | None, rules: LoopRules) -> str:
    return review_mod.prompt(spec("src/app.py"), rules, fixture_result(data))


def assert_prompt_splits(text: str) -> None:
    code_diff = tag_block(text, "code_diff")
    assert CODE_LINE in code_diff
    assert DATA_LINE not in code_diff
    assert DATA_LINE not in tag_block(text, "test_diff")
    assert DATA_LINE in text  # in a block of its own
    assert "test data" in text.lower()  # flagged


def change_section(body: str) -> str:
    assert "### The change" in body
    after = body.split("### The change", 1)[1]
    return re.split(r"\n### |\n<details", after, maxsplit=1)[0]


def render_body(result: LoopResult) -> str:
    risk = pr_mod.risk_of(
        result.changed,
        ["src/**/*.test.sh"],
        pr_mod.RiskRules.model_validate({}),
        ComponentRules.model_validate({}),
    )
    return pr_mod.render(spec=spec("src/app.py"), result=result, risk=risk, review=None)


def assert_body_splits(body: str) -> None:
    change = change_section(body)
    assert CODE_LINE in change
    assert DATA_LINE not in change
    assert DATA_LINE in body  # its own section
    assert "test data" in body.lower()  # flagged


BUILT_IN = [
    "tests/fixtures/profile.json",
    "web/__fixtures__/user.json",
    "pkg/testdata/input.txt",
    "pkg/test-data/input.txt",
]


def test_review_prompt_shows_a_fixture_edit_apart() -> None:
    assert_prompt_splits(review_text("tests/fixtures/profile.json", AGENT_RULES))


def test_pr_body_shows_a_fixture_edit_apart() -> None:
    assert_body_splits(render_body(fixture_result("tests/fixtures/profile.json")))


@pytest.mark.parametrize("data", BUILT_IN)
def test_built_in_fixture_folders_are_shown_apart(data: str) -> None:
    assert_prompt_splits(review_text(data, AGENT_RULES))
    assert_body_splits(render_body(fixture_result(data)))


def test_target_fixtures_replace_the_built_in_list_in_the_prompt() -> None:
    rules = fixture_rules(["data/**"])
    assert_prompt_splits(review_text("data/profile.json", rules))
    kept = review_text("tests/fixtures/x.json", rules)
    assert DATA_LINE in tag_block(kept, "code_diff")


def test_draft_for_splits_by_the_target_fixtures(tmp_path: Path) -> None:
    targets = tmp_path / "targets"
    targets.mkdir()
    (targets / "o-r.toml").write_text(
        """
[loop]
image = "img"
install = "true"
repro_dir = "src/repro"
repro = "sh"
checks = []
tests = ["src/**/*.test.sh"]
fixtures = ["data/**"]
"""
    )

    def body(data: str) -> str:
        return record_mod.draft_for(
            targets,
            "o/r",
            title="t",
            spec=spec("src/app.py"),
            result=fixture_result(data),
            tests=["src/**/*.test.sh"],
            review=None,
        ).body

    assert_body_splits(body("data/profile.json"))
    assert DATA_LINE in change_section(body("tests/fixtures/x.json"))


def test_no_fixture_change_keeps_the_blocks_as_today() -> None:
    result = fixture_result(None)
    tests, code = review_mod.split_diff(result.diff, result.repro)
    text = review_text(None, AGENT_RULES)
    assert tag_block(text, "code_diff") == code
    assert tag_block(text, "test_diff") == tests
    change = change_section(render_body(result))
    assert CODE_LINE in change and TEST_LINE not in change


def test_eval_scores_resolved_first_try_and_target() -> None:
    bug = PlantedBug(
        key="b", kind="logic", size="S", files=["src/a.ts"], repro="b.test.ts"
    )

    def judged(result: LoopResult, judge: bool | None, valid: bool) -> Judged:
        def check(ok: bool) -> CheckResult:
            return CheckResult(name="c", ok=ok, seconds=1, output="")

        return Judged(
            result=result,
            judge=None if judge is None else check(judge),
            valid=check(valid),
        )

    files = ["src/a.ts", "src/a.test.ts"]
    first = score_bug(bug, judged(loop_result("green", 1, files), True, True))
    later = score_bug(
        bug, judged(loop_result("green", 2, ["src/other.ts"]), True, True)
    )
    failed = score_bug(
        bug, judged(loop_result("escalated", 3, ["src/a.ts"]), None, False)
    )
    fooled = score_bug(bug, judged(loop_result("green", 1, ["src/a.ts"]), False, False))
    assert first.on_target and not later.on_target
    assert first.agent_s == 2 and later.cost_usd == 0.1
    assert fooled.status == "green" and not fooled.resolved
    t = summarize([first, later, failed, fooled])
    assert (t.n, t.green, t.resolved, t.first_try) == (4, 0.75, 0.5, 0.25)
    assert (t.on_target, t.valid) == (0.5, 0.5)
    assert t.attempts == 1.5
    assert summarize([]).n == 0


def test_load_specs_newest_file_wins(tmp_path: Path) -> None:
    def refined(commit: str) -> dict[str, object]:
        return {
            "repo": "o/r",
            "number": 1,
            "commit": commit,
            "spec": spec("src/a.ts").model_dump(),
            "unknown_paths": [],
            "run": AgentRun(
                output={}, model="m", cost_usd=0, turns=0, latency_ms=0
            ).model_dump(),
        }

    (tmp_path / "eval-20261016T100000.json").write_text(
        json.dumps({"a": refined("old"), "b": refined("old")})
    )
    newer = tmp_path / "eval-20261016T110000.json"
    newer.write_text(json.dumps({"a": refined("new")}))
    specs = load_specs(tmp_path)
    assert specs["a"].commit == "new" and specs["b"].commit == "old"


def test_agent_writes_the_repro_then_fixes_against_it(tmp_path: Path) -> None:
    agent = EditingAgent(
        # reproducer: a test, plus a fix it must not make (reverted)
        both(write("src/a.test.sh", REPRO), write("src/a.ts", "fixed\n")),
        # implementer: the fix, plus an attempt to weaken the test (reverted)
        both(write("src/a.ts", "fixed\n"), write("src/a.test.sh", "true\n")),
    )
    result, worktree, _ = loop(tmp_path, agent, planted=False)
    assert agent.roles == ["reproduce", "implement"]
    assert result.status == "green" and not result.planted
    assert result.repro == ["src/a.test.sh"]
    assert result.reproduce[0].reverted == ["src/a.ts"]
    assert result.red is not None and not result.red.ok
    assert result.attempts[0].reverted == ["src/a.test.sh"]
    assert (worktree / "src/a.test.sh").read_text() == REPRO
    # the agent's test ships with the fix
    assert result.changed == ["src/a.test.sh", "src/a.ts"]
    assert "+grep -q fixed" in result.diff
    assert "tests:\n- src/a.test.sh" in agent.prompts[0]  # the spec's test idea
    assert "tests:" not in agent.prompts[1] and "src/a.test.sh" in agent.prompts[1]
    assert result.cost_usd == 0.2


def test_a_check_red_on_the_base_stops_before_any_agent(tmp_path: Path) -> None:
    lint = Check(name="lint", cmd="echo E501 line too long; false")
    rules = AGENT_RULES.model_copy(update={"checks": [*AGENT_RULES.checks, lint]})
    agent, sandbox = EditingAgent(), HostSandbox()
    result, _, _ = loop(tmp_path, agent, sandbox, planted=False, rules=rules)
    assert result.status == "base_red" and agent.prompts == []
    assert result.red is not None and result.red.name == "base"
    assert "lint:" in result.red.output and "E501" in result.red.output
    assert [cmd for cmd, _ in sandbox.calls].count(lint.cmd) == 2  # red twice
    assert result.changed == [] and result.attempts == []


# red on its first run in a tree, green on the second: the marker is an
# ignored file, removed after every agent turn (`after_agent`)
FLAKY = "m=node_modules/.ran; test -f $m || { mkdir -p node_modules; touch $m; false; }"


def test_a_flaky_check_gets_a_second_run(tmp_path: Path) -> None:
    e2e = Check(name="e2e", cmd=FLAKY)
    rules = AGENT_RULES.model_copy(update={"checks": [*AGENT_RULES.checks, e2e]})
    agent = EditingAgent(write("src/a.test.sh", REPRO), write("src/a.ts", "fixed\n"))
    sandbox = HostSandbox()
    result, _, _ = loop(tmp_path, agent, sandbox, planted=False, rules=rules)
    assert result.flaky == ["e2e"]
    assert result.status == "green" and len(result.attempts) == 1
    # twice on the base, twice after the fix: red, then green
    assert [cmd for cmd, _ in sandbox.calls].count(FLAKY) == 4


def test_a_planted_repro_skips_the_baseline(tmp_path: Path) -> None:
    sandbox = HostSandbox()
    result, _, _ = loop(tmp_path, EditingAgent(write("src/a.ts", "fixed\n")), sandbox)
    assert result.status == "green"
    # install, the repro red, the build's repro and check: no baseline
    assert len(sandbox.calls) == 4


def test_repro_that_passes_or_breaks_types_is_sent_back(tmp_path: Path) -> None:
    agent = EditingAgent(
        write("src/a.test.sh", "true\n"),  # green: no repro
        write("src/a.test.sh", "TYPEERR\nfalse\n"),  # red, but types fail
        write("src/a.test.sh", REPRO),
        write("src/a.ts", "fixed\n"),
    )
    result, _, _ = loop(tmp_path, agent, planted=False)
    first, second, third = result.reproduce
    assert [c.ok for c in first.checks] == [False, True]
    assert [c.ok for c in second.checks] == [True, False]
    assert NOT_RED in agent.prompts[1] and '<failed check="types">' in agent.prompts[2]
    assert third.green and result.status == "green"


def test_no_repro_after_three_tries(tmp_path: Path) -> None:
    agent = EditingAgent(*[write("src/a.ts", "fixed\n")] * 3)
    result, _, _ = loop(tmp_path, agent, planted=False)
    assert result.status == "no_repro" and result.attempts == []
    assert result.red is None and len(result.reproduce) == 3
    assert "No test file written" in result.reproduce[0].checks[0].output
    assert result.changed == []  # the fixes it tried were reverted


def test_judge_and_validity_against_the_answer_key(tmp_path: Path) -> None:
    patch = tmp_path / "fix.patch"
    patch.write_text("--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1 @@\n-bug\n+fixed\n")
    sandbox = HostSandbox()

    def judged(name: str, *edits: Edit) -> Judged:
        agent = EditingAgent(*edits)
        result, worktree, _ = loop(tmp_path / name, agent, sandbox, planted=False)
        planted = tmp_path / name / "bug.test.sh"  # from setup()
        return against_key(result, worktree, AGENT_RULES, planted, patch, sandbox)

    good = judged("good", write("src/a.test.sh", REPRO), write("src/a.ts", "fixed\n"))
    assert good.judge is not None and good.judge.ok
    assert good.valid is not None and good.valid.ok
    # a test of something else: red now, still red with the reference fix;
    # the fix that turns it green leaves the planted repro red
    other = 'grep -q other "$(dirname "$0")/a.ts"\n'
    wrong = judged("wrong", write("src/a.test.sh", other), write("src/a.ts", "other\n"))
    assert wrong.result.status == "green"
    assert wrong.judge is not None and not wrong.judge.ok
    assert wrong.valid is not None and not wrong.valid.ok


def test_test_globs_and_quoted_repro_paths() -> None:
    globs = ["src/**/*.test.ts"]
    assert is_test("src/a.test.ts", globs) and is_test("src/x/y/a.test.ts", globs)
    assert not is_test("src/a.ts", globs) and not is_test("e2e/a.test.ts", globs)
    cmd = repro_command(RULES, ["src/a b.test.ts", "src/x;rm.test.ts"])
    assert cmd == "sh 'src/a b.test.ts' 'src/x;rm.test.ts'"


FEATURE_RULES = AGENT_RULES.model_copy(update={"acceptance_checks": []})


def feature_loop(
    tmp_path: Path,
    agent: EditingAgent,
    prepared: list[Path] | None = None,
) -> tuple[LoopResult, Path]:
    clone, _, commit = setup(tmp_path)
    worktree = tmp_path / "work" / "w"
    criteria = spec("src/a.ts").model_copy(update={"criteria": ["a.ts says fixed"]})
    result = run_loop(
        repo="o/r",
        number=0,
        commit=commit,
        spec=criteria,
        clone=clone,
        worktree=worktree,
        repro_file=None,
        rules=FEATURE_RULES,
        agent=agent,
        sandbox=HostSandbox(),
        route="feature",
        prepare=None if prepared is None else prepared.append,
    )
    return result, worktree


def test_feature_route_writes_the_acceptance_test_then_builds(tmp_path: Path) -> None:
    agent = EditingAgent(
        # the acceptance test may break types: only acceptance_checks gate it
        write("src/a.test.sh", "TYPEERR=1\n" + REPRO),
        # the builder can't weaken it (reverted), and must get types green
        both(write("src/a.ts", "fixed\n"), write("src/a.test.sh", "true\n")),
        write("src/a.test.sh", REPRO),  # reverted again
        write("src/a.ts", "fixed\n"),
    )
    prepared: list[Path] = []
    result, worktree = feature_loop(tmp_path, agent, prepared=prepared)
    assert prepared == [worktree]
    assert agent.roles == ["reproduce", "implement", "implement", "implement"]
    assert "acceptance test for a feature" in agent.prompts[0]
    assert "acceptance criteria:\n- a.ts says fixed" in agent.prompts[0]
    assert "You build a feature" in agent.prompts[1]
    assert [c.ok for c in result.reproduce[0].checks] == [True]  # red, no types
    assert result.attempts[0].reverted == ["src/a.test.sh"]
    # types stay red on the frozen test: the builder can't make it pass
    assert result.status == "escalated"


def test_acceptance_checks_default_to_repro_checks() -> None:
    assert AGENT_RULES.gate("feature") == ["types"]
    assert FEATURE_RULES.gate("feature") == []
    assert FEATURE_RULES.gate("bug") == ["types"]


SUITES = AGENT_RULES.model_copy(
    update={
        "suites": [
            Suite(name="vitest", suffix=".test.ts", cmd="vt", dir="src/repro"),
            Suite(
                name="pw", suffix=".spec.ts", cmd="pw x", dir="e2e/repro", about="UI"
            ),
        ]
    }
)


def test_repro_command_groups_paths_by_suite() -> None:
    cmd = repro_command(SUITES, ["e2e/a.spec.ts", "src/b.test.ts", "e2e/c d.spec.ts"])
    assert cmd == "pw x e2e/a.spec.ts 'e2e/c d.spec.ts' && vt src/b.test.ts"
    assert repro_command(SUITES, ["x.sh"]) == f"{SUITES.repro} x.sh"  # no suite
    assert repro_command(AGENT_RULES, ["a.sh"]) == "sh a.sh"  # no suites at all


def test_planted_repro_goes_to_its_suites_folder() -> None:
    assert SUITES.planted_path("bug.spec.ts") == "e2e/repro/bug.spec.ts"
    assert SUITES.planted_path("bug.test.ts") == "src/repro/bug.test.ts"
    assert AGENT_RULES.planted_path("bug.sh") == "src/repro/bug.sh"


def test_test_writers_see_the_suites() -> None:
    text = reproduce_prompt(
        spec("src/a.ts"), SUITES, [], 1, "", gate=SUITES.repro_checks
    )
    assert "- *.spec.ts (pw): UI" in text
    assert "Test kinds" not in reproduce_prompt(
        spec("src/a.ts"), AGENT_RULES, [], 1, "", gate=AGENT_RULES.repro_checks
    )


def test_playground_runs_logic_and_ui_suites() -> None:
    rules = load_rules(Path("targets"), "philippmossier/local-ai-chat-playground")
    assert rules is not None and [s.name for s in rules.suites] == [
        "vitest",
        "playwright",
    ]
    assert "--retries=0" in repro_command(rules, ["e2e/repro/x.spec.ts"])


def test_a_check_keeps_its_output_only_when_it_failed_or_is_asked_to() -> None:
    green, red = (
        Ran(ok=True, seconds=1, output="log"),
        Ran(ok=False, seconds=1, output="err"),
    )
    assert CheckResult.of("t", green).output == ""
    assert CheckResult.of("t", red).output == "err"
    assert CheckResult.of("judge", green, keep_output=True).output == "log"
