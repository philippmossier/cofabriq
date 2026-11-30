# Run the flow

One process's part of a run: `flow start` up to the first gate, then one more each time a gate is answered.

## Why

A run waits for a person at its gates, sometimes for hours, so it can't be one
long process. LangGraph saves the run's state after every step (a checkpoint in
Postgres), the process ends at the gate, and the answer resumes it in a new
process (`serve`, or `flow resume`). Each process is its own trace; a resumed
one links back to the first, the way an HTTP call carries a `traceparent`
header (ADR-010, ADR-011).

One process at a time works a flow: it holds a Postgres advisory lock on the
flow's thread while it runs (`graph.lease`), so the browser's Approve and a
`flow resume` in a terminal can't both build in one worktree. A step cut off
mid-way (a killed process) is rerun from its input: the build from the
approved test's commit, the review from the build's; what its agents had spent
is in a ledger written per call, so a rerun doesn't get the budget again.

Alternative: a durable-execution engine (Temporal, Inngest) would also restart
a run that crashed, at the price of a workflow server to run. Not needed while
a person starts every run.

## Code

`cofabriq.loop.graph.invoke`
