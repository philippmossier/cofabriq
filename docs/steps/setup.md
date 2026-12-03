# Setup: a clean copy, an install, the checks on the base

A throwaway git worktree of the target at the spec's commit, the target's own install in a container, and every check run once on the unchanged code.

## Why

Every run starts from the same tree the spec was written against, so a red
test means the bug, not leftovers. The install is the only command with
network, and it runs before the agent has changed anything: the target's own
lockfile, as a developer would install it. From here on, everything runs with
`--network none` (ADR-007), and sees what the install left (node_modules, the
caches) through an overlay: what a check writes there is gone when it exits.

Then the checks run on the base, before any agent is paid for. A check that
is already red would fail every attempt and end the run as "escalated", blamed
on a change that never caused it; red twice here, the run stops as
`base_red`. A check that goes red, then green, is flaky: later, a red run of
it gets one more try instead of costing an attempt. A planted repro skips this
step: it sits in the tree red by design.

## Code

`cofabriq.loop.run.start_stage`, `cofabriq.loop.run.baseline`
