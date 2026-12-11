# Glossary

The words cofabriq's docs, PRs and CLI output use, one line each.

## The run

| Word | Means |
| --- | --- |
| target | A repository cofabriq works on, described by `targets/<owner>-<name>.toml`: how to install it, its checks, which files are tests. |
| playground | The demo target: a small React chat app with bugs planted on purpose, so the right fix is known. |
| own target | Your own repo, added with `repo add` and proven with `repo check` (0.9). Its file lives in `targets/own/`, not in git. |
| local ticket | A ticket written in cofabriq (`L1`, `L2`, ...), never on GitHub. Works everywhere an issue number does. |
| run, flow | One issue through refine, the two gates, build and review. `run` drives it in one terminal process; `flow` pauses at each gate and resumes in another process (or the browser). |
| refine | The first agent step: reads the code, writes the spec. Read-only. |
| spec | Refine's plan as a typed object: the cause, the files and lines, sketches of the edit, how a test will show the bug (`proof`), assumptions, size. |
| plan gate | The run stops until you approve or reject the spec. Nothing is paid for past this point before you answer. |
| test gate | The run stops with an agent-written test that fails on the unchanged code. You approve it, send it back with a reason (at most 3 times), or stop. |
| red, green | A test or check that fails, passes. A new test must be red on the unchanged code, else it doesn't show the bug. |
| frozen test | The test you approved. The build is judged against it, and an edit to it is undone. |
| build | The agent step that fixes the code against the frozen test; cofabriq runs the checks after each attempt (at most 3). |
| review gate | A second, read-only agent reviews the change. A finding blocks only when a proof test makes it executable. |
| proof test | A test the review gate writes for a reviewer's finding: it must quote the spec and be red on the change, or the finding doesn't block. |
| handoff | The finished change, handed back as two commits (the test first) on a branch in cofabriq's own clone and as a patch. You pull it; cofabriq writes nothing into your folder or to GitHub. |
| draft PR | Only with `--apply`, only on the playground: a branch pushed and a draft PR opened. Nothing is merged. |
| risk tier | Low, medium or high on the result, from path rules in the target file. Tells a reviewer how carefully to read. |
| sentinel | A plain-code check of a promise the target makes (the playground: no new network host outside its CSP), run before review. |
| lessons | What went wrong across runs (rejected plans and tests, proven findings), turned into proposed rules for the target's `CLAUDE.md`. Never written there by cofabriq. |
| kill switch | `cofabriq stop`: no agent starts while it is set; runs in progress end at their next agent call. |

## Where it runs

| Word | Means |
| --- | --- |
| agent | The Claude Code CLI (`claude -p`), started per step with a tool list, a turn cap and a budget. No shell. |
| sandbox | A podman container that sees only the worktree. No network, except for the install. Every command of the target runs here. |
| worktree | A fresh git checkout per run, outside the repo, removed at the end. |
| baseline | Every check run on the unchanged code before any agent (0.10). Red twice: the run stops as `base_red`, no agent paid for. Red then green: the check is flaky and gets a second try later. |
| fixtures | Test data a target's tests read (`[loop] fixtures`). The test writer may add to them; the fix may not change them. |
| protected | Files no agent may change (lockfiles, CI config). An edit is undone before the checks run. |
| trace, span | Each step's start and end, written to `data/traces/<run>.jsonl` (OpenTelemetry). The browser's step view is built from them. |

## Measuring

| Word | Means |
| --- | --- |
| planted bug | A bug put into the playground (or cofabriq) on purpose, with a reference fix and a hidden test. The right answer is known by construction. |
| removed feature | A feature taken out of the playground by a patch; its own tests are the hidden judge. |
| hidden tests | The tests that judge a result. The agent never sees them. |
| wrong fix, witness | A fix an agent was told to get wrong on purpose (the reviewer's negatives); a witness is a test that catches one the planted test missed. |
| real set | 97 real issues from six Python libraries, filed after the agent model's training cutoff, each fixed upstream by one merged PR with tests (0.10). |
| case | One issue in the real set, with the commit before its fix (the base) and the merge. |
| proof (of a case) | That a case can judge anything: the target's checks green on the base, the PR's tests red there and green with the PR's code. |
| flip | One of the PR's tests that fails on the base and passes with the maintainers' fix. A result is judged by its flips. |
| resolved | The run went green, every flip passes on cofabriq's code, no other test went red, and every test file loaded. |
| names | Red only because a test calls something only the maintainers' fix added (a new keyword, a private helper). Counted apart, not as resolved. |
| rejudge | Every stored run judged again with the judge as it is now, without paying for a new run. |
| screen, solvable | One model call per case reads the issue, the fix and its tests, and says whether the issue alone is enough to reach a fix the tests accept. Those cases are solvable. It reads the fix, so it scores the eval and never reaches the loop. |
| in-scope flip | A flip that checks what the issue describes. A solvable case is judged on those only; the PR's other tests count neither way. |
| floor | A number that can only be too low, never too high: the real-set rates are floors because nobody approves anything at the gates and the judge is the maintainers' exact fix. |
| k, tries | How often each case ran (k=2: twice). "In every try" and "in at least one" count cases, not tries. |
| interval | The Wilson 95% interval after each rate (`[0.48, 0.64]`): the range the true rate most likely sits in, given how few cases there are. |
| hit@k | Whether refine's plan names a file the real fix changed among its first k files. |
| dogfood | Of the changes cofabriq handed back on its own repo, how many reached `main`, matched line by line. |
