"""The coding agent cofabriq delegates to: Claude Code in headless mode.

cofabriq doesn't parse code (scope cut); reading it is this agent's job.
One call = one fresh session in a working directory, a fixed tool list and
a JSON Schema the final answer must match. `claude -p` over the Agent SDK:
the SDK drives the same CLI, so cost and behaviour are the same, and the
subprocess needs no dependency. Swap when a step needs hooks.

Flags that make a run reproducible and contained:
- `--bare` (API key): none of the caller's own Claude Code setup (user
  CLAUDE.md, memory, hooks, plugins); auth is `ANTHROPIC_API_KEY` only.
- `--append-system-prompt-file`: the target's own CLAUDE.md, as a dev's
  agent would see it. Both modes skip CLAUDE.md discovery (and `--add-dir`
  doesn't bring it back, measured), so it is passed in explicitly; parent
  directories' CLAUDE.md files (cofabriq's own, a dev's private one) never.
  As committed, not as it is in the worktree: a test run in the sandbox
  can rewrite that file, and it would become the next agent's system
  prompt (`committed_rules`).
- `--safe-mode` (subscription): `--bare` never reads an OAuth token, so the
  same isolation comes from safe mode (no CLAUDE.md, hooks, plugins, skills;
  the target's own `.claude/settings.json` hooks included) plus an empty
  `CLAUDE_CONFIG_DIR` per run. Opt-in for the dev's own runs: Anthropic
  doesn't allow offering claude.ai login to others, so cofabriq never does.
- `--restricted` + `--tools`: no Bash or code-running tools, file tools
  confined to the working directory.
- `--strict-mcp-config`: no MCP servers.
- `--max-budget-usd`: the run stops at the cap.
- `--max-turns`: and at a turn cap far above a normal run's (5-13), so a
  stuck agent ends before the budget does.
- `--permission-mode acceptEdits`, only with a writing tool: a headless run
  has nobody to ask. `--restricted` still keeps edits in the working
  directory and refuses git and settings files. No tool runs code: what the
  agent writes is only executed by cofabriq, in the sandbox (`sandbox.py`).

The kill switch: a stop file or `COFABRIQ_STOP` halts every agent call
before it starts (`Halted`, not an `AgentError`: the loop doesn't spend its
next attempt on it), and a `Guard` gives one run a budget across all its
agents.
"""

import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, Field, ValidationError

from cofabriq import tracing
from cofabriq.files import write_atomic
from cofabriq.git import base_commit, git, try_git

READ_ONLY = ("Read", "Grep", "Glob")
EDIT = (*READ_ONLY, "Edit", "Write")


class Tokens(BaseModel):
    """A session's tokens, summed over its models. The prompt cache decides
    the cost as much as the turns: a cache read costs a tenth of an input
    token, a cache write more than one."""

    input: int = 0  # not from the cache
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0


class AgentRun(BaseModel):
    output: dict[str, object]  # the structured answer, matching the schema
    model: str
    cost_usd: float
    turns: int
    latency_ms: int
    tokens: Tokens = Field(default_factory=Tokens)  # runs before it: zeros


class AgentError(RuntimeError):
    """A run that ended without a usable answer; `cost_usd`: what it still
    cost (a run stopped at its budget or turn cap is billed)."""

    def __init__(self, message: str, cost_usd: float = 0.0) -> None:
        super().__init__(message)
        self.cost_usd = cost_usd


class Halted(RuntimeError):
    """The kill switch: a stop was asked for, or the run's budget is spent.
    Not an `AgentError`, so no retry catches it."""


STOP_ENV = "COFABRIQ_STOP"


def stop_reason(stop_file: Path) -> str | None:
    """Why agents must not start, or None: the stop file or the env var."""
    if os.environ.get(STOP_ENV, "") not in ("", "0"):
        return f"{STOP_ENV} is set"
    if stop_file.exists():
        return f"{stop_file} exists (`cofabriq stop --clear` removes it)"
    return None


@dataclass(frozen=True)
class ApiKey:
    key: str  # ANTHROPIC_API_KEY, billed per token


@dataclass(frozen=True)
class Subscription:
    token: str  # from `claude setup-token`: the dev's own Claude plan


type Auth = ApiKey | Subscription


class Agent(Protocol):
    """Runs one session in `cwd` and returns its answer matching `schema`."""

    def __call__(
        self, prompt: str, schema: dict[str, object], cwd: Path
    ) -> AgentRun: ...


@dataclass(frozen=True)
class ClaudeCode:
    auth: Auth
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    tools: tuple[str, ...] = READ_ONLY
    budget_usd: float = 1.0
    max_turns: int = 40
    timeout_s: float = 600
    binary: str = "claude"
    stop_file: Path = Path("data/STOP")
    target_rules: bool = True  # the target's CLAUDE.md (off: an ablation)

    def editing(self, budget_usd: float) -> "ClaudeCode":
        """The same agent with Edit/Write (the implementer of the loop)."""
        return replace(self, tools=EDIT, budget_usd=budget_usd)

    def command(
        self, schema: dict[str, object], cwd: Path, rules: Path | None = None
    ) -> list[str]:
        """`claude -p` as argv; the prompt goes in on stdin (see `__call__`).
        `rules`: the target's CLAUDE.md (`committed_rules`)."""
        writes = bool({"Edit", "Write"} & set(self.tools))
        return [
            self.binary,
            "-p",  # headless: one prompt in, one answer out, no UI
            # none of the caller's own Claude Code setup (see the docstring)
            "--bare" if isinstance(self.auth, ApiKey) else "--safe-mode",
            "--restricted",  # no code-running tools, files confined to cwd
            "--strict-mcp-config",  # no MCP servers
            "--no-session-persistence",  # nothing saved for --resume
            "--tools",  # the only tools the agent gets
            ",".join(self.tools),
            # the target's own rules (see the docstring)
            *(["--append-system-prompt-file", str(rules)] if rules else []),
            # only when it can write: approve edits without asking
            *(["--permission-mode", "acceptEdits"] if writes else []),
            "--model",
            self.model,
            "--effort",
            self.effort,
            "--max-budget-usd",  # the run stops at this cost
            str(self.budget_usd),
            "--max-turns",  # and at this many turns
            str(self.max_turns),
            "--output-format",  # one JSON result: answer, cost, turns
            "json",
            "--json-schema",  # the final answer must match this schema
            json.dumps(schema),
        ]

    def __call__(self, prompt: str, schema: dict[str, object], cwd: Path) -> AgentRun:
        reason = stop_reason(self.stop_file)
        if reason is not None:
            raise Halted(f"stopped: {reason}")
        with tracing.agent(
            "claude-code",
            self.model,
            self.tools,
            self.budget_usd,
            code=ClaudeCode.__call__,
        ) as span:
            tracing.capture(span, prompt=prompt)
            start = time.perf_counter()
            with (
                tempfile.TemporaryDirectory(prefix="cofabriq-claude-") as config,
                tempfile.TemporaryDirectory(prefix="cofabriq-rules-") as kept,
            ):
                rules = committed_rules(cwd, Path(kept)) if self.target_rules else None
                try:
                    done = subprocess.run(
                        self.command(schema, cwd, rules),
                        input=prompt,  # stdin: no argv size limit, not in `ps`
                        capture_output=True,
                        text=True,
                        cwd=cwd,
                        env=_env(self.auth, Path(config)),
                        timeout=self.timeout_s,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    # a failed attempt like any other, not a crash mid-step
                    # (a resume would then take the half-edited tree as its
                    # start); what it cost is unknown, so its cap is charged
                    tracing.agent_ran(span, self.model, self.budget_usd, 0)
                    why = f"claude timed out after {self.timeout_s:.0f} s"
                    raise AgentError(why, self.budget_usd) from exc
            latency_ms = round((time.perf_counter() - start) * 1000)
            try:
                run = parse(done.stdout, done.stderr, latency_ms)
            except AgentError as exc:
                tracing.agent_ran(span, self.model, exc.cost_usd, 0)
                raise
            tracing.agent_ran(span, run.model, run.cost_usd, run.turns)
            t = run.tokens
            tracing.agent_tokens(
                span,
                t.input,
                t.output,
                cache_read=t.cache_read,
                cache_write=t.cache_write,
            )
            tracing.capture(span, answer=run.output)
        return run


def committed_rules(cwd: Path, dest: Path) -> Path | None:
    """The target's CLAUDE.md as committed at the commit the run started
    from (the newest one not by cofabriq), copied to `dest`; None without
    one. Never the file in the worktree, which sandboxed code can write."""
    base = base_commit(cwd)
    if base is None:
        return None
    found, _ = try_git(cwd, "cat-file", "-e", f"{base}:CLAUDE.md")
    if not found:
        return None
    path = dest / "CLAUDE.md"
    path.write_text(git(cwd, "show", f"{base}:CLAUDE.md"), "utf-8")
    return path


def _env(auth: Auth, config: Path) -> dict[str, str]:
    """The caller's environment minus any Claude Code session it runs in
    (cofabriq itself may be started from one) and any credential, plus the
    one `auth` names. An API key outranks an OAuth token in Claude Code, so a
    stray key would silently bill a subscription run: none is passed."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("CLAUDE_CODE_", "ANTHROPIC_"))
        and k not in ("CLAUDECODE", "CLAUDE_CONFIG_DIR")
    }
    match auth:
        case ApiKey(key):
            env["ANTHROPIC_API_KEY"] = key
        case Subscription(token):
            env["CLAUDE_CODE_OAUTH_TOKEN"] = token
            env["CLAUDE_CONFIG_DIR"] = str(config)  # no user settings or login
    return env


class _Usage(BaseModel):
    """One model's share of a session (`modelUsage`)."""

    input: int = Field(default=0, alias="inputTokens")
    output: int = Field(default=0, alias="outputTokens")
    cache_read: int = Field(default=0, alias="cacheReadInputTokens")
    cache_write: int = Field(default=0, alias="cacheCreationInputTokens")


class _Result(BaseModel):
    """The fields of the `--output-format json` result cofabriq reads."""

    subtype: str
    is_error: bool = False
    result: str | None = None
    structured_output: dict[str, object] | None = None
    total_cost_usd: float = 0.0
    num_turns: int = 0
    model_usage: dict[str, _Usage] = Field(default={}, alias="modelUsage")


def _tokens(usage: dict[str, _Usage]) -> Tokens:
    return Tokens(
        input=sum(u.input for u in usage.values()),
        output=sum(u.output for u in usage.values()),
        cache_read=sum(u.cache_read for u in usage.values()),
        cache_write=sum(u.cache_write for u in usage.values()),
    )


def parse(stdout: str, stderr: str, latency_ms: int) -> AgentRun:
    """The result line, or AgentError."""
    try:
        result = _Result.model_validate_json(stdout)
    except ValidationError as exc:
        raise AgentError(f"no JSON from claude: {stderr.strip()[:500]}") from exc
    cost = result.total_cost_usd
    if result.is_error or result.subtype != "success":
        raise AgentError(f"claude run failed: {result.result or result.subtype}", cost)
    if result.structured_output is None:
        raise AgentError("claude returned no structured output", cost)
    return AgentRun(
        output=result.structured_output,
        model=next(iter(result.model_usage), "unknown"),
        cost_usd=result.total_cost_usd,
        turns=result.num_turns,
        latency_ms=latency_ms,
        tokens=_tokens(result.model_usage),
    )


class Guard:
    """One run's budget across all its agents (refine, test writer,
    builder, reviewer, proofs). Thread-safe: an eval runs several bugs at
    once, each with its own guard."""

    def __init__(self, budget_usd: float, spent_usd: float = 0.0) -> None:
        self.budget_usd = budget_usd
        self.spent_usd = spent_usd  # a resumed run starts where it stopped
        self.ledger: Path | None = None
        self._lock = threading.Lock()

    def track(self, ledger: Path) -> None:
        """From here on every cost is written to `ledger` as it is spent, and
        what it holds already counts: a checkpoint keeps the spending only
        when a step ends, and a step cut off mid-way (a killed process)
        would else be paid again on resume, past the budget."""
        with self._lock:
            self.ledger = ledger
            if ledger.is_file():
                kept = float(json.loads(ledger.read_text("utf-8"))["spent_usd"])
                self.spent_usd = max(self.spent_usd, kept)

    def remaining(self) -> float:
        with self._lock:
            return self.budget_usd - self.spent_usd

    def add(self, cost_usd: float) -> None:
        with self._lock:
            self.spent_usd += cost_usd
            if self.ledger is not None:
                data = json.dumps({"spent_usd": self.spent_usd})
                write_atomic(self.ledger, data.encode())


@dataclass(frozen=True)
class Guarded:
    """An agent whose calls count against a `Guard`: each call's own budget
    is clamped to what the run has left, and none starts once it is spent."""

    agent: ClaudeCode
    guard: Guard

    @property
    def model(self) -> str:
        return self.agent.model

    def editing(self, budget_usd: float) -> "Guarded":
        return Guarded(self.agent.editing(budget_usd), self.guard)

    def __call__(self, prompt: str, schema: dict[str, object], cwd: Path) -> AgentRun:
        left = self.guard.remaining()
        if left <= 0.01:
            spent = self.guard.spent_usd
            raise Halted(
                f"run budget ${self.guard.budget_usd:.2f} spent (${spent:.2f})"
            )
        clamped = replace(self.agent, budget_usd=min(self.agent.budget_usd, left))
        try:
            run = clamped(prompt, schema, cwd)
        except AgentError as exc:  # a failed run still cost something
            self.guard.add(exc.cost_usd)
            raise
        self.guard.add(run.cost_usd)
        return run
