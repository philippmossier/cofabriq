# Architecture: a map of the repository

What cofabriq does in one paragraph: an issue (a bug report or a small
feature request) comes in, an agent reads the code and writes a spec, the dev
approves it, an agent writes a test that fails first, another one changes the
code until the test and the project's checks pass, a separate reviewer checks
the change, and the dev gets a draft PR. Code the agents write only ever runs
in a container. Every stage is measured on a demo app with bugs planted and
features removed on purpose.

## The folders

| Folder | What's in it |
| --- | --- |
| `src/cofabriq/` | the Python package: the CLI and everything it runs (below) |
| `ui/` | the viewer and browser gate: Vite, React, TanStack Router + Query, shadcn; its API client is generated from `ui/openapi.json`; `e2e/` its browser tests (recorded runs in `e2e/fixtures/data/`, and the live journey) |
| `targets/` | one TOML file per repository cofabriq works on: its components, how to install and test it, its risk tiers, its invariant (`[sentinel]`); `own/` (not in git) the dev's own repos from `repo add`, each with the proof `repo check` wrote |
| `playground/` | the demo app's answer keys: `seed.toml` (issues with expected labels), `bugs.toml` + `bugs/` (22 planted bugs, their repros and reference fixes), `features.toml` + `features/` (9 removed features), `hard.toml` + `hard/` (5 harder bugs), `playground.py` (seed or reset the demo repo) |
| `evals/` | frozen eval sets from real repos (issue numbers only): duplicates, missing info, impact |
| `tests/` | pytest, one file per module, no network; what several modules share lives apart: `builders.py` (the smallest valid issue, spec, loop result, review), `fakes.py` (agents, the host sandbox, the embedder, recorded GitHub pages), `gitrepo.py` (throwaway git repos) |
| `docs/` | `adr/` (12 decisions), `evals.md` (every number), `how-it-works.md`, `intake.md`, this file, `steps/` (one page per step of a run, shown in the step view), `demo/` (screenshots) |
| `skills/ticket/` | the `/ticket` Claude Code skill: a rough note into a ticket |
| `data/` | not in git: everything cofabriq fetches and produces (below) |

### Inside `src/cofabriq/`

| Module | Role |
| --- | --- |
| `cli/` | every command, one module per layer: `context.py` (documents, the decision graph, MCP, the repo map), `issues.py` (`fetch-issues`, `triage`, `impact`), `loop.py` (`refine`, `run`, `flow`, `intake`, `serve`, `lessons`, `stop`), `repos.py` (`repo add`, `repo check`), `evals.py` (`eval ...`); `common.py` holds the typer apps and the helpers they share, `render.py` the terminal output |
| `config.py` | settings from `.env` |
| `tracing.py` | OpenTelemetry: every graph node, agent session, OpenAI call and sandbox command is a span (metadata only); each run's spans go to `data/traces/`, and to an OTLP backend when one is set |
| `runsteps.py` | reads a run's spans back as a step tree for the step view: time, cost, turns, payloads, the step docs |
| `targets.py` | the per-repo target file (`targets/<owner>-<name>.toml`, one table per concern), the repo slug and the clone folder, the playground's name |
| `git.py` | every git call on a target repo, a clone or a worktree, without the caller's `GIT_*` variables (inside a git hook they point at the wrong repo) |
| `files.py` | result files under `data/`: the time stamp in their names, the stamped writes of runs and evals, the newest record per key over them, the atomic write every cache and index goes through |
| `untrusted.py` | untrusted text in prompts: issues, documents, check output and findings go in a tag they can't close early, and a quote a model gives back counts only if it is in the text it saw |
| `llm.py` | the OpenAI side: the model, its price, one structured call behind every step (verdict, rerank, card, extraction), and the cached batch the evals run (one stored record per issue and prompt version, saved even when a call fails) |
| `context/` | the docs layer from the project's first version: fetch, parse, chunk, embed docs into Postgres, extract decisions into Neo4j; behind the MCP tools `search`, `decisions`, `affected` |
| `issues/` | GitHub issues in: the GraphQL source, the local store, vectors for duplicates (the text cleaned first, an optional rerank of the top 50), the triage card, the readiness check for missing info |
| `map/` | the repo map from git history: files to components, co-change, which commit fixed which issue; behind `impact` |
| `loop/` | the factory itself (below) |
| `eval/` | one module per eval: the planted sets, the metrics |
| `serve.py`, `serve_guard.py` | the HTTP API for the viewer and its trust boundary (Host, Origin, token) |
| `mcp_server.py` | the MCP tools for Claude Code |

### Inside `loop/`, in the order a run uses it

| Module | Step |
| --- | --- |
| `onboard.py` | before any run, once per repo of the dev's own: `[loop]` proposed from its files with checked quotes, then proven in the sandbox (install, checks, a canary per suite); a failed check proposed again with its output, twice at most |
| `repo_jobs.py` | the Repos page's propose and check as background jobs, one at a time per repo, the check's steps live; what a repo's setup is comes from the files in `targets/own/` |
| `intake.py` | is the ticket blocked, is another cofabriq PR still open, is the spec ready |
| `refine.py` | issue -> spec (problem, files, criteria, plan, open questions, size), read-only agent |
| `graph.py` | the run as a LangGraph graph with pauses at the plan and test gates: `cofabriq run` drives it in one process, `cofabriq flow` across processes |
| `run.py` | the stages: start (worktree, install), test (written first, must fail), build (fix attempts); write boundaries; screenshots |
| `worktree.py` | the throwaway worktree the stages and the evals work in: what changed, files put back, local layer commits |
| `engine.py` | the coding agent (`claude -p`, no shell), the kill switch, the run budget |
| `sandbox.py` | the target's commands in podman, network only for the install |
| `sentinel.py` | the target's invariant, checked in code before review |
| `gate.py`, `review.py` | the separate reviewer; a finding blocks only when a test proves it |
| `pr.py`, `publish.py` | risk tier and draft PR body; `--apply` pushes a branch and opens a draft PR |
| `record.py` | the graph's tail: the sentinel for the gate, the draft, the run record in `data/runs/` |
| `lessons.py` | rules for the target's CLAUDE.md from what went wrong |

## The parts and where they keep things

```mermaid
graph LR
    classDef ext fill:#eeeeee,stroke:#9e9e9e
    classDef store fill:#e3f2fd,stroke:#1565c0
    classDef human fill:#fde2e2,stroke:#c62828,stroke-dasharray: 4 3

    DEV(["Dev"]):::human
    GH(["GitHub"]):::ext
    CC(["Claude Code CLI<br/>the coding agent"]):::ext
    PODMAN(["podman<br/>the target's commands"]):::ext

    subgraph cofabriq
        CLI["cli/<br/>run, flow, intake, eval..."]
        SERVE["serve.py<br/>API + viewer"]
        ISSUES["issues/<br/>fetch, triage"]
        MAP["map/<br/>repo history"]
        LOOP["loop/<br/>refine, stages, gate,<br/>sentinel, PR"]
        GRAPH["loop/graph.py<br/>the run and its gates"]
        EVAL["eval/<br/>answer keys, metrics"]
    end

    UI["ui/<br/>viewer, browser gate"]

    PG[("Postgres<br/>issue vectors, docs,<br/>flow checkpoints")]:::store
    NEO[("Neo4j<br/>repo map")]:::store
    DATA[("data/<br/>issues, specs, runs,<br/>screenshots, lessons")]:::store

    DEV --> CLI
    DEV --> UI
    UI --> SERVE
    SERVE --> DATA
    SERVE --> GRAPH
    CLI --> ISSUES
    CLI --> LOOP
    CLI --> GRAPH
    CLI --> EVAL
    GRAPH --> LOOP
    GRAPH --> PG
    ISSUES --> GH
    ISSUES --> PG
    MAP --> NEO
    LOOP --> CC
    LOOP --> PODMAN
    LOOP --> DATA
    LOOP -- "--apply: branch + draft PR" --> GH
    EVAL --> LOOP
```

### `data/` (local, not in git)

| Folder | Written by | Holds |
| --- | --- | --- |
| `data/issues/` | `fetch-issues`, `triage`, `run` | GitHub issues as JSON |
| `data/clones/` | `refine`, `run` | full clones of the targets (cofabriq's cache) |
| `~/.cache/cofabriq/work/` (`WORK_DIR`) | the loop | one git worktree per run, removed afterwards; outside the repo, away from the eval answer keys |
| `data/refine/` | `eval refine` | specs (`eval-*` bugs, `features-*` features and hard bugs) |
| `data/runs/` | `run`, flows, evals | run records, PR bodies (`*.pr.md`), screenshots (`<run>/`) |
| `data/verdicts/`, `data/rerank/` | `eval dedupe`, `triage` | cached duplicate verdicts and reranked candidate lists |
| `data/lessons/` | gate rejections, `lessons --propose` | rejection reasons, proposed rules |
| `data/traces/` | every run and flow | each run's steps (`<run>.jsonl`, a line per start and end) and what each step got and gave (`<run>/`) |
| `data/journey/` | `make journey` | one folder per live journey: screenshots, page text, the run's JSON, the draft PR body |
| `data/STOP` | `cofabriq stop` | while it exists, no agent starts |

## User journeys

### 1. Triage an issue (0.1)

```mermaid
flowchart LR
    A(["Issue on GitHub"]) --> B["cofabriq triage n<br/>fetch, embed"]
    B --> C["card: type, component,<br/>duplicate with a quote,<br/>missing info + reply draft"]
    C --> D(["Dev: route it"])
```

### 2. Fix a bug from the terminal (`cofabriq run`, 0.2)

```mermaid
sequenceDiagram
    actor Dev
    participant C as cofabriq
    participant A as Agent (Claude Code)
    participant S as Sandbox (podman)
    Dev->>C: cofabriq run 54
    C->>A: refine (read-only)
    A-->>C: spec
    C->>Dev: plan gate: approve?
    Dev-->>C: yes
    C->>A: write a failing test
    C->>S: test: must be red
    C->>Dev: test gate: how it fails, approve?
    Dev-->>C: yes (or: write it again, with a reason)
    loop max 3 attempts
        C->>A: fix (the test is frozen)
        C->>S: test, types, lint, all tests
    end
    C->>C: sentinel (privacy contract, in code)
    C->>A: review (own context)
    C->>A: prove findings with tests
    C->>S: screenshots (UI bugs)
    C-->>Dev: draft PR body (dry run) or a draft PR (--apply)
```

`run` and `flow` are one graph (`loop/graph.py`): `run` keeps its
checkpoints in memory and answers each gate in the terminal; on a planted
bug its answer key judges the tree in the graph's `record` step.

### 3. A feature, approved in the browser (`cofabriq flow`, 0.3 to 0.5)

```mermaid
sequenceDiagram
    actor Dev
    participant T as /ticket (dev's Claude Code)
    participant C as cofabriq
    participant P as Postgres (checkpoints)
    participant B as Browser (serve --write)
    Dev->>T: rough note
    T-->>Dev: ticket draft (note kept)
    Dev->>C: gh issue create, cofabriq intake 83
    C-->>Dev: ready
    Dev->>C: cofabriq flow start 83 --type feature
    C->>C: refine: criteria, readiness
    C->>P: pause at the plan gate (process exits)
    Dev->>B: Approve the plan
    B->>C: answer (token)
    C->>C: acceptance test, must be red
    C->>P: pause at the test gate
    Dev->>B: Approve the test (frozen from here)
    C->>C: build, checks, sentinel, review, screenshots
    C-->>B: done: PR body and run in the viewer
```

### 4. Start and judge a run in the browser (0.8)

```mermaid
sequenceDiagram
    actor Dev
    participant B as Browser (serve --write)
    participant C as cofabriq (background thread)
    participant T as data/traces
    Dev->>B: Issues: Start #51
    B->>C: start (intake checks, then refine)
    C->>T: a line per step start and end
    B->>T: poll the step tree every second
    C-->>B: plan gate: lines to touch, sketches, proof
    Dev->>B: Approve the plan
    C-->>B: test gate: how the test fails
    Dev->>B: Write it again: "also test a title one character shorter"
    C->>C: worktree reset, a new test with the reason
    C-->>B: test gate again
    Dev->>B: Approve the test (frozen from here)
    C->>C: build, checks, sentinel, review
    C-->>B: result card, the run, the draft PR body
```

At most 3 rewrites per flow; "Stop the run" ends it, and every rejection is
kept for `lessons`. A finished flow can be started again: refine then reads
why the last one ended.

### 5. Measure (every version)

```mermaid
flowchart LR
    K["answer key<br/>planted bugs, removed features"] --> P["eval bug-set / feature-set<br/>(free: the key is valid)"]
    P --> R["eval refine<br/>right file? size?"]
    R --> L["eval loop<br/>test red, fixed, hidden test green"]
    L --> G["eval gate<br/>right published, wrong not"]
    G --> D["docs/evals.md"]
```

### 6. Learn from what went wrong (0.6)

```mermaid
flowchart LR
    F["findings the gate proved"] --> S["cofabriq lessons<br/>numbered signals"]
    J["rejections with a reason"] --> S
    S --> R["--propose: up to 5 rules,<br/>each citing its signals"]
    R --> Dev(["Dev copies the good ones<br/>into the target's CLAUDE.md"])
```

A **signal** is one incident, numbered `s1`, `s2`, ... in the order collected.
There are three kinds:

| Kind | Comes from |
| --- | --- |
| proven finding | a review-gate finding that a test quoting the spec proved red on the fix |
| rejected plan | the dev pressed Reject at the plan gate, with the reason given |
| rejected test | the dev pressed Reject at the test gate (the test is red on purpose there; the dev judges whether it tests the right thing) |

`--propose` is one read-only agent run over all signals of a repo. It writes
at most 5 rules in total per run, each citing the signal ids it comes from; a
rule that cites an id that doesn't exist is dropped in code. The result is a
draft in `data/lessons/` and is never written into the target. A rejected
plan ends the flow; a rejected test is written again with the reason (0.8),
and either reason is kept as a signal.

Where the signals come from today: the proven findings in the first draft
(36 signals, 5 rules) all come from the 8 fixes an implementer was told to get
wrong on purpose, since the loop makes no natural mistakes on the demo sets.

### 7. Stop everything

`cofabriq stop` creates `data/STOP`; every agent checks it before it starts,
so runs and evals end at their next step with status `halted` (no retry spends
an attempt on it). `cofabriq stop --clear` lets them run again.

## Where to start reading

1. `README.md`, then this file.
2. `docs/how-it-works.md`: each step in prose.
3. `docs/adr/006` to `011`: the decisions that shaped the loop.
4. Code, in the order of journey 2: `loop/refine.py`, `loop/run.py`
   (`start_stage` to `pack`), `loop/engine.py`, `loop/sandbox.py`,
   `loop/gate.py`, `loop/sentinel.py`, `loop/pr.py`; then `loop/graph.py` and
   `serve.py` for journey 3, `tracing.py` and `runsteps.py` for journey 4.
5. `targets/philippmossier-local-ai-chat-playground.toml`: everything the loop
   knows about a target, in one file.
6. `docs/evals.md`: the numbers and what they don't show.
