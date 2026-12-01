# ADR-014: Layers checked in `make check`, one service for the terminal and the browser

## Status

Accepted, 2026-11-30 (0.9.1).

## Context

By 0.9 the code had grown layers nobody had written down. The loop
(`loop/`) used only `issues.model` and `map.components` from below, nothing
imported the CLI, and there were no cycles, but none of it was checked: one
convenient import would have turned a direction around.

The application layer lived in the CLI. What a run needs before an agent
starts (the target's `[loop]`, an own repo proven by `repo check`, the
agent's credentials, the checks before a start) sat in `cli/` and ended in
`typer.Exit`. The browser gate (`serve --write`) got those functions
injected into `FlowRunner`, so a CLI exit happened inside an HTTP request:
a 500 whose body read `Exit: `. The terminal and the browser had also
started to drift (`--restart` vs Start again, a check one of them skipped).

A flow's status was read through the same deps: every poll of the Flows
page built the target's rules and agent, and one own repo that wasn't
proven any more turned `GET /api/flows` into a 500 for every flow.

## Decision

- **One service, domain errors.** `src/cofabriq/service.py` holds what the
  CLI and the API share: GitHub access, `loop_rules`, `agent`, `flow_deps`,
  `refresh_issue`, `blocker_issues`, `prepare_start`. It raises
  `NotConfigured` (the target or the agent isn't set up) or `Refused` (this
  start can't go ahead), never a CLI exit. The CLI translates them to exit 1
  (`cli/common.exits`), the API to 503 and 409.
- **Reading needs no set-up.** A flow's status comes from a graph compiled
  with stub deps (`graph.read_only_deps`) over one connection pool; the
  thread list is one `SELECT DISTINCT thread_id`. Only working a flow builds
  its target's deps.
- **The layers are a contract**, checked by import-linter in `make check`
  (contracts in `pyproject.toml`):
  cli > serve | mcp_server > service > eval > loop > map > issues > context.
  The leaves (config, files, git, llm, steps, targets, tracing, untrusted)
  import none of them. The loop imports no GitHub client, issue store, map
  database or OpenAI client.

## Consequences

- A refusal reaches the browser as a reason (409, 503), and the page shows
  it. A start that can't run is refused before any GitHub read or clone.
- A new import that turns a layer around fails before review, with the
  contract's name in the output.
- The service sits above `loop/`, not in it: refreshing an issue and
  checking its blockers need `issues.github`, which the loop may not import.
- Tests that patched CLI internals patch the service now.

## Alternatives considered

- **The service inside `loop/`.** Keeps the package count, but the loop
  would then reach GitHub, which is exactly what its contract excludes.
- **A package split** (engine, loop, evals as separate distributions). One
  consumer, and LangGraph's checkpoint allow-list (`graph.ALLOWED`) is keyed
  on module paths: moving models breaks paused flows. The contracts give
  the boundaries without the move.
- **Catching `typer.Exit` in the API.** Treats the symptom: the message
  would still be written for a terminal, and the drift between the two
  paths would stay.
