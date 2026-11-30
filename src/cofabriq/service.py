"""What a run needs before any agent starts, the same for the terminal and
the browser: GitHub access, the target's rules, the agent, a flow's
dependencies, and the checks before a start.

It fails with domain errors, never with a CLI exit: `NotConfigured` (the
target or the agent isn't set up; the CLI exits 1, the API answers 503)
and `graph.Refused` (this start can't go ahead; the CLI exits 1, the API
answers 409). A `typer.Exit` raised inside a request used to reach the
browser as a 500 reading `Exit: `.

Layers (import-linter, `make check`): cli and serve over this, this over
eval and loop, loop over issues and map, those over context and the leaves.
"""

import sys
from functools import cache

from cofabriq.config import get_settings
from cofabriq.issues import tickets as tickets_mod
from cofabriq.issues import token as token_mod
from cofabriq.issues import triage as triage_mod
from cofabriq.issues.fetch import load_issue
from cofabriq.issues.github import GitHubIssueSource
from cofabriq.issues.model import Issue, IssueRef, key_label, parse_key
from cofabriq.loop import graph as graph_mod
from cofabriq.loop import intake as intake_mod
from cofabriq.loop import onboard as onboard_mod
from cofabriq.loop import refine as refine_mod
from cofabriq.loop import run as run_mod
from cofabriq.loop.engine import ApiKey, Auth, ClaudeCode, Guard, Guarded, Subscription
from cofabriq.steps import Steps
from cofabriq.targets import clone_dir

Refused = graph_mod.Refused


class NotConfigured(Exception):
    """The target or the agent isn't set up for this: the message says what
    to do (a target file without `[loop]`, an own target `repo check` hasn't
    proven, no agent credentials)."""


@cache
def github_token() -> tuple[str | None, token_mod.TokenSource | None]:
    """GITHUB_TOKEN, else `gh auth token` if opted in (asked once)."""
    settings = get_settings()
    env = settings.github_token.get_secret_value() if settings.github_token else None
    return token_mod.resolve(env, settings.github_token_from_gh)


@cache
def github_access() -> token_mod.Access:
    """The token's source and whether it could write (one read of GitHub
    for a token that lists its scopes)."""
    token, source = github_token()
    return token_mod.access(source, token_mod.scopes(token) if token else None)


def github(repo: str) -> GitHubIssueSource | None:
    """The read-only GitHub source for `repo`; None without a token."""
    token, _ = github_token()
    if token is None:
        return None
    return GitHubIssueSource(repo, token, comments=get_settings().issue_comments)


def loop_rules(target: str) -> run_mod.LoopRules:
    """The target file's `[loop]`; NotConfigured when it has none, or when
    it is the dev's own and not proven by `repo check` as it is now."""
    targets_dir = get_settings().targets_dir
    rules = run_mod.load_rules(targets_dir, target)
    if rules is None:
        raise NotConfigured(f"no [loop] in the target file of {target}")
    why = onboard_mod.unproven(targets_dir, target)
    if why is not None:
        raise NotConfigured(f"{target}: {why}")
    return rules


@cache
def _on_your_plan() -> None:
    """Said once per process: `serve` builds the agent on every request."""
    print("agent: your Claude plan; costs shown are API list prices", file=sys.stderr)


def agent() -> ClaudeCode:
    """The coding agent with the configured auth; NotConfigured without it."""
    settings = get_settings()
    auth: Auth
    if settings.agent_auth == "subscription":
        if settings.claude_code_oauth_token is None:
            raise NotConfigured(
                "CLAUDE_CODE_OAUTH_TOKEN is not set (`claude setup-token`)"
            )
        auth = Subscription(settings.claude_code_oauth_token.get_secret_value())
        _on_your_plan()
    elif settings.anthropic_api_key is None:
        raise NotConfigured("ANTHROPIC_API_KEY is not set (see .env.example)")
    else:
        auth = ApiKey(settings.anthropic_api_key.get_secret_value())
    return ClaudeCode(
        auth=auth,
        model=settings.agent_model,
        effort=settings.agent_effort,
        stop_file=settings.stop_file,
        target_rules=settings.agent_target_rules,
    )


def flow_deps(target: str, spent_usd: float = 0.0) -> graph_mod.Deps:
    """What a flow's nodes need for `target`, its budget minus `spent_usd`."""
    settings = get_settings()
    rules = loop_rules(target)
    guard = Guard(settings.run_budget_usd, spent_usd)
    reader = Guarded(agent(), guard)
    return graph_mod.Deps(
        clone=clone_dir(settings.clones_dir, target),
        work_dir=settings.work_dir,
        rules=rules,
        reader=reader,
        editor=reader.editing(budget_usd=1.0),
        sandbox=run_mod.sandbox_for(rules, target),
        guard=guard,
        targets_dir=settings.targets_dir,
        runs_dir=settings.runs_dir,
        lessons_dir=settings.lessons_dir,
    )


def refresh_issue(repo: str, key: str, steps: Steps) -> Issue | None:
    """The stored issue, refreshed from GitHub first if there is a token; a
    local ticket as stored (GitHub isn't asked)."""
    settings = get_settings()
    kind, number = parse_key(key)
    if kind == "local":
        return tickets_mod.load_ticket(settings.tickets_dir, repo, number)
    source = github(repo)
    if source is None:
        steps.note("GitHub", "skipped: no GITHUB_TOKEN, local copy", ok=False)
        return load_issue(settings.issues_dir, repo, number)
    with steps.step("GitHub", f"checking #{number}") as done:
        got = triage_mod.refresh_issue(source, settings.issues_dir, number)
        done(triage_mod.fetched(number, got))
    return got[0] if got is not None else load_issue(settings.issues_dir, repo, number)


def blocker_issues(tickets: list[Issue]) -> dict[IssueRef, Issue]:
    """The tickets' blockers as GitHub has them now (read-only; the local
    store without a token). A blocker that can't be read stays out: it then
    counts as open."""
    known: dict[IssueRef, Issue] = {}
    for ref in dict.fromkeys(b for t in tickets for b in intake_mod.blockers(t)):
        source = github(ref.repo)
        if source is None:
            got = load_issue(get_settings().issues_dir, ref.repo, ref.number)
        else:
            got = source.issue(ref.number)
        if got is not None:
            known[ref] = got
    return known


def prepare_start(target: str, key: str, steps: Steps) -> Issue:
    """What a run checks before anything is paid, the same for `run`, `flow
    start` and the browser's Start: the target set up for the loop, the
    issue fresh from GitHub (a local ticket as stored), no open blocker, the
    clone at the default branch. Refused or NotConfigured say why not."""
    loop_rules(target)  # before any GitHub read or clone
    agent()  # a start without credentials would fail in the background
    issue = refresh_issue(target, key, steps)
    if issue is None:
        raise Refused(f"{key_label(key)} is not stored for {target}")
    (ticket,) = intake_mod.slices([issue], blocker_issues([issue]), [])
    if ticket.state == "blocked":
        raise Refused(f"{issue.label} {ticket.reason}: start it once that is merged")
    settings = get_settings()
    clone = clone_dir(settings.clones_dir, target)
    with steps.step("clone", f"updating {clone}") as done:
        commit = refine_mod.update_clone(
            target, clone, targets_dir=settings.targets_dir
        )
        done(f"{clone} at {commit[:7]}")
    return issue
