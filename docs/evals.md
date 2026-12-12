# Evals

Every retrieval or agent change gets a number. The 0.2 loop is measured on
bugs planted in a demo app (truth by construction), triage on real issue
histories (frozen snapshots).

## 0.11: the real set, a fairer judge and a solvable subset

Reading the 57 never-fixed cases of 0.10 found three judge artifacts, now
fixed: a PR closing two issues judged each by both (werkzeug#3323/#3324,
pytest#14705/#14716: out of the set), the files a fix's tests read never
placed (pydantic-settings#916's `conftest.py`: the judge places them now),
and packaging's property tests counted as code. The set is rebuilt as it
stood on 2026-12-03 (`eval real-set --until`), and every stored run is
judged again (`eval real-rejudge`, free): 97 proven cases, no new paid run.

Then the solvable screen (`eval real-screen`, $0.04 for the set): one LLM
call per case reads the issue as first filed, the merged fix and its tests,
and says whether the issue is enough to reach a fix those tests accept
(with a quote checked against the issue) and which flipped tests check what
the issue describes. A solvable case is judged on those flips only (the
others count neither way; any other test red, or a test file not loaded,
still fails it). Frozen in `evals/real-screen.json`.

| k=2, the 0.10 runs judged again | solvable | all |
| --- | --- | --- |
| cases | 72 | 97 |
| resolved | 81/144 [0.48, 0.64] | 83/194 [0.36, 0.50] |
| resolved in both runs / in at least one | 37 / 44 | 38 / 45 |
| at least once, by size: one code file / two or three / more | 30/48 / 12/17 / 2/7 | 33/63 / 11/26 / 1/8 |
| red only on a name the merged fix added, not counted | | 8/194 |
| refine names a file the fix changed, first / in its top 3 | | 183/194 / 191/194 |
| cost per run, refine and the loop | | $0.47 |

The README counts bugs, each judged on all its flips, so the two groups add
up: 41 of the 72 solvable cases resolved in at least one run, 4 of the 25
others, 45 of 97 (before the judge fixes: 44 of 101).

Judged on in-scope flips only, 3 cases resolve that don't on all of them
(pytest#15410, #15201, #15005: the PR's other tests check something the
issue never asks for). One stays red: pydantic-settings#1021, where a test
file holding no in-scope flip doesn't load, on a name only the merged fix
added. Excusing that file would also hide a regression in its older tests,
so it stays a miss.

What it doesn't say:

- **An oracle's reading.** The screen reads the fix; it scores the eval and
  never reaches the loop. It is lenient: it keeps 10 of the 24 cases the
  0.10 reading called out of reach, so the solvable rate is a floor. It is
  wrong on 4 of the 45 cases the agent fixed (more-itertools#1358,
  packaging#1333, pydantic-settings#1064, pytest#14909: screened out,
  fixed anyway).
- **Noise.** One screen pass varies by about 4 cases (76, then 72 with the
  same prompt); the frozen file keeps the headline fixed. A stricter
  prompt screened out 14 of the 45 fixed cases and was dropped: tuning the
  screen toward the agent's results would make the subset circular.

## 0.10: real issues, judged by their own fix's tests

Every number above comes from bugs cofabriq planted itself. This set is work
somebody else did: issues in six Python libraries (pydantic-settings, pytest,
werkzeug, more-itertools, packaging, pluggy) filed after the agent model's
training cutoff (2026-07-01), each closed as completed by one merged pull
request with code and test files in it.

| | |
| --- | --- |
| candidates: one merged PR, code and tests, a single base (`eval real-set`) | 111 (109 bugs, 2 features; S 70, M 32, L 9) |
| proven: the base green with the tool versions it pinned, the PR's tests red there and green with its code (`eval real-proof`) | 101/111 (99 bugs, 2 features; S 64, M 28, L 9) |
| runs (k=2: each issue twice) | 202 |
| resolved: the loop green, and test by test every test the PR flipped green on the agent's code, no other test red, every test file loaded | 81/202 [0.34, 0.47] |
| the same judged by whole test files (k=1's judge) | 83/202 [0.35, 0.48] |
| red only on a name the merged fix added (a private helper, a new keyword), not counted | 8/202 |
| issues resolved in both runs / in at least one | 37/101 / 44/101 |
| by size: one code file / two or three / more | 62/128 [0.40, 0.57] / 17/56 [0.20, 0.43] / 2/18 [0.03, 0.33] |
| per repo | more-itertools 21/24, pluggy 6/12, pytest 23/58, pydantic-settings 23/60, packaging 5/22, werkzeug 3/26 |
| green, but not resolved | 109/202 |
| the agent's own test green on the merged fix (it tests what the fix changed) | 135/202 |
| refine names a file the fix changed, first / in its top 3 | 191/202 / 199/202 |
| cost per run, refine and the loop | $0.47 |

k=1 on the first 72 proven cases gave 31/72 [0.32, 0.55]; those runs are
round 1 of k=2 for them, judged again test by test (`eval real-rejudge`).

How a case is run (`eval real`): refine reads the issue as first filed (the
oldest revision of its body, no comments, open), the plan and test gates are
approved as written, the loop runs on the commit the PR merged onto. The
PR's test files at the merge are the judge, hidden from the agent until the
loop is done. A flip is a test that is not green on the base and green with
the merged fix (from the proof's reports); unittest's `-v` lines or JUnit
XML say which test did what. Gates without a person make this a floor for
what a dev reviewing the plan and the test would get.

The 109 green runs that aren't resolved, by what the hidden tests said:

| | runs |
| --- | --- |
| no flipped test green: the agent fixed something, not what the PR tests | 47 |
| some flips green, fewer than half / half or more | 15 / 29 |
| every flip green, but a test that was green went red | 7 |
| red only on a name the merged fix added | 8 |
| a test file didn't load | 3 |

Why the 57 issues never fixed failed, read case by case (issue as filed,
spec, the agent's diff, the merged fix, the failing tests; one reader
model per case, spot-checked by hand, so a judgement, not a measurement):

| cause | issues | example |
| --- | --- | --- |
| the maintainers decided something the issue doesn't say | 24 | pytest#15432: the issue proposes a one-line fix, the agent made it; the PR added an `empty=` keyword and kept the old default with a warning |
| right idea, an edge missed | 12 | pydantic-settings#1161: the same regex in the same two places, with `\d` (matches non-ASCII digits) where the PR wrote `[0-9]` |
| right behaviour, another name, signature or message | 9 | pytest#15366: the right condition, its own warning text |
| the tests check more than the issue | 8 | werkzeug#3323 and #3324 share one PR, so each is judged by the other's tests too (so are pytest#14705 and #14716); pydantic-settings#916: the agent's diff is the PR's, but the PR's tests need a fixture from its `conftest.py`, which the judge doesn't bring |
| never green, or broke another test | 4 | pluggy#733: validate-then-commit as the PR did, minus one re-check |

The largest group has a pattern: 7 of the 24 are a library's way of
changing behaviour. The issue asks for a change; the maintainers kept the
old behaviour working with a deprecation warning (werkzeug#3247: the agent
removed the attribute, the PR deprecated it; pytest#14808: the agent
raised, the PR warned). Would a dev at the plan gate have caught it? For 1
of the 57 clearly yes (refine's own open question asked "is a deprecation
warning acceptable?", and the gate approved it as written), maybe for 17, no for
39: the answer came later, in the PR.

What it doesn't say:

- **A floor, still.** The PR's tests check the merged implementation, not
  only the behaviour; a "names" run (pytest#15435 asks for
  `_rm_rf_lock_last`) is not counted, and neither is a different but valid
  reading of the issue. A flip that doesn't pass on the agent's code counts
  as not fixed even when the report shows no failure for it: 2 runs green
  by whole files miss one flip each (packaging#1449's `[201]` case,
  pytest#15370).
- **10 of 111 not proven.** 6 whose PR tests are green on the base already
  (nothing to flip), 4 that can't be checked there: no lockfile at the
  base, an unpinned ruff in a requirements file, a real mypy error, a
  benchmark red on the base. Tool drift was the rest: lint and type checks
  now run with each base's own pinned ruff and mypy (from its
  `.pre-commit-config.yaml`), which took the set from 72 to 101.
- **k=2.** 7 of the 44 issues it resolved at all, it resolved only once.
- **Uneven repos.** more-itertools 21/24, werkzeug 3/26 and packaging 5/22.
- Python libraries only, mostly one-file fixes, one model in every role.

### What cofabriq built of its own repo

`eval dogfood --repo philippmossier/cofabriq` (free). Every change
cofabriq handed back on a local ticket of its own repo, matched line by line
(added and removed, non-blank) against `main`'s commits after the run; the
commit that kept most of the patch's lines took it. Counted from the run
records, because the step commit on `main` is the dev's squash and says
nothing about who wrote it.

| Ticket | Run ended | On `main` | Lines kept |
| --- | --- | --- | --- |
| L1: "Take it" fails once the ticket ran again | approved | edited, in 0.9 step 4 | 94% of 54 |
| L2: a local ticket can't be closed | approved | edited, in its own commit | 100% of 136 |
| L3: a fixture edited to pass a wrong proof test | blocked (review gate) | no change handed back | - |
| L4: `[loop] fixtures`, the boundary only | approved | edited, 0.10 step 3 | 99% of 152 |
| L5: test data shown apart | approved | edited, 0.10 step 3b | 96% of 181 |

Built: 4 of 5 runs, none as is, all four edited; 4 of the 28 commits on
`main` since the first run carry one (as of Dec 9). "Edited" means at least half of the
patch's lines are in the commit, and the commit changes those files further;
"as is" needs the commit to change them exactly as the patch does. The
edits on top were small: the proof writer kept away from fixtures (L4, a
concern the reviewer raised), one shared diff splitter (L5), docs lines.
A count, not a rate: five runs, every ticket written to be small.

## After 0.9: firmer judges, intervals, base rates

The numbers below were measured again with a stricter judge, each rate with
its Wilson 95% interval, and the triage precisions also at the rate the store
really has.

| | Before | Now |
| --- | --- | --- |
| loop, 10 planted logic bugs | 10/10, all first try (planted test only) | 30/30 over 3 rounds [0.89, 1.00], all first try, $0.12 per bug (S 15/15, M 12/12, L 3/3); judged by the planted test and every known hole |
| stored right fixes against the known holes (11 tests, 8 bugs) | - | 0/8 fail one [0.00, 0.32] |
| wrong set, provably wrong | at 0.6 the planted test alone passed 9 of 10 deliberately wrong fixes | 10/10 provably wrong: 6 by known holes, 4 by fresh witnesses (4/4 confirmed) |
| review gate, right fixes published | 10/10 (the set it was tuned on) | 10/10 [0.72, 1.00] |
| review gate, wrong fixes blocked or repaired | 8/8 (the set it was tuned on) | 10/10 [0.72, 1.00]: 10 repaired, 0 blocked, 0 leaked [0.00, 0.28]; 20 proof tests, 90% valid; $0.27 per case |
| missing-info card, held-out split | precision 0.79 (balanced set) | 0.79 balanced, 0.53 at the store's 23% info-needed rate, recall 0.37 |
| duplicate verdict, vscode, strict / cluster | precision 0.41 / 0.51 (balanced set) | 0.41 / 0.51 balanced, 0.14 / 0.17 at the store's 11% duplicate rate |
| 5 bugs planted in cofabriq, agent without the target's CLAUDE.md | with it: 5/5, 4 first try | refine names the cause file first 5/5; resolved 5/5 [0.57, 1.00], 4 first try |

The gate run: `data/runs/gate-20261130T220422.json` on the frozen
`evals/cases-playground-0.9.json`, 10 right and 10 wrong fixes the gate was
never tuned on. Every wrong fix got a proven finding in the first review, was
fixed against its proof test and published right by the judge. One of them
(`too-slow-suggests-lighter`) ended `unproven`: its proof test assumed a q4
weight format for a test profile that uses q4f16, so it was red with the
reference fix too (invalid); the implementer made it pass by editing that
fixture, and the second review's blocker on the fixture edit had no test to
prove it. The code is right by the judge, but the published change carries a
fixture edit nobody asked for.

How the numbers are made now:

- Every rate carries its Wilson 95% interval (`eval/stats.py`); 10/10 is
  [0.72, 1.00], not 100%.
- The judge is the planted test plus the bug's known holes: every test that
  was red on a wrong fix and green with the reference fix, from confirmed
  witnesses and valid proofs. A right fix that fails a hole is not right.
- The review and gate evals replay a frozen case list in `evals/` (each
  case's file and spec hash); a gone file or a changed spec is refused.
- A run carries its spec, so a replay reviews against the spec the fix was
  built from.
- A gate case that never got a review (a usage limit, an agent error) counts
  as failed, not skipped.
- Triage precision is also given at the store's base rate
  (`readiness.base_rate`, `dedupe.base_rate`), next to the balanced set's.

What they don't say:

- One model in every role: implementer, wrong-maker, witness, reviewer.
- The new wrong set comes from the same wrong-maker prompt on the same 10
  bugs, so it is not independent of the set the gate was tuned on, and a
  wrong diagnosis in the spec can't occur in it (the spec is the approved
  one).
- k=3 measures run-to-run variance on the same 10 bugs, not a broader set.
- The ablation withheld only the target's CLAUDE.md; docstrings and `docs/`
  stayed in the worktree.
- Precision at the base rate is a best case: the readiness set's negatives
  are fixed bugs, easier than a typical issue.

## 0.9: your own repo, proposed and proven

`repo add` proposes `[loop]` for a repo it has never seen; `repo check`
proves it in the sandbox (install, every check green, a canary per suite red
when written to fail and green when written to pass). `eval repo-add` runs
both on 6 repos of different stacks at GitHub's default branch and counts a
repo only when the proposal is proven **as the agent wrote it**. The judge is
the check, not a reference file: a different config that proves the same
thing counts.

| Repo | Stack | Unedited | What failed |
| --- | --- | --- | --- |
| local-ai-chat-playground | pnpm, vitest + Playwright | proven | |
| cofabriq | uv, pytest, pyright | no | install: the image tag doesn't exist |
| unjs/ufo | pnpm, vitest | proven | |
| sindresorhus/p-map | npm, ava | proven | |
| pallets/click | uv, pytest | no | install: the image tag doesn't exist |
| spf13/cobra | Go | no | a test fails on the untouched code: it expects a non-root user, the sandbox runs as root |

`data/onboard/eval-20261116T223951.json`: **3/6 proven unedited**, 95% of
the cited commands quoted from the file they name, $0.12 and 32 s per
proposal, the check 20-50 s on a warm cache.

- Both image misses are `ghcr.io/astral-sh/uv` tags that look right and
  don't exist; the agent can't look up a registry. The check names it
  (`manifest unknown`) in a second; a repair round (the failure back to the
  agent, bounded) is the obvious next step.
- cobra's miss is the sandbox's, not the proposal's: a dev edit can't fix a
  test that needs a non-root user.
- The first run scored 2/6: ufo failed because the sandbox only gave pnpm
  11 its store folder, and pnpm 10 put its store into the worktree (the
  install guard caught it). Fixed in the sandbox, not in the prompt.
- By hand before the eval, cofabriq took 4 attempts and 2 edits to proven
  (UI checks dropped: the image's Node no longer bundles corepack; `CI=` in
  front of pytest: the sandbox sets `CI`, and cofabriq's conftest then fails
  database tests instead of skipping them). Two lessons went into the
  prompt as the sandbox's contract (setup runs offline too, no git in the
  container); one into the sandbox (a cache volume every toolchain shares,
  labelled for every container, or SELinux on podman's VM keeps one
  container's files from the next).
- The canary pair caught a wrong red: with the cache unreadable, the failing
  canary went red only because the runner couldn't start; the passing
  canary showed it.

### The repair round, on repos the prompt never saw

A failed check can go back to the agent ("Propose again with this
failure"): the file as checked and each failed step's output, fenced as
data, at most twice. The prompt was written looking at the misses above,
so it is measured on 6 other repos (`evals/repos-heldout.toml`, picked
before the first run): `eval repo-add --repos evals/repos-heldout.toml
--repair 2`.

| Repo | Stack | First | After 1 | After 2 | What failed, what the repair did |
| --- | --- | --- | --- | --- | --- |
| tj/commander.js | npm, jest | proven | | | |
| lukeed/kleur | npm, uvu | no | proven | | tests decide on colour from `TERM` and `FORCE_COLOR`: the repair set them per check, citing the line in the code that reads them |
| pytest-dev/pluggy | uv, pytest, mypy | proven | | | |
| BurntSushi/toml | Go | no | no | proven | `go run tool@v` looks the version up online: built in the install instead; then that staticcheck version flags the untouched code (CI runs the latest), so round 2 **left the lint check out** and says so |
| sharkdp/hexyl | Rust | no | no | no | clippy not in the image, then cargo's home in the worktree, then an integration test red on the untouched code |
| rack/rack-test | Ruby, bundler | no | proven | | gems installed into the worktree (no ignore rule for `vendor/`): moved to the shared cache |

`data/onboard/eval-20261117T102511.json`: **proven 2/6 unedited, 4/6 after
one round, 5/6 after two**, $0.27 per repo with its rounds (about $0.12 per
proposal), 94% of the cited commands quoted from their file.

- One of the three repairs proves a weaker file: toml's lint check is gone.
  The check can only say the commands it was given work; which checks
  matter is the dev's call, which is why the notes say what was left out.
- Every repair named the cause from the output and the repo (the line in
  kleur's code, the missing ignore rule), not from a guess. hexyl's three
  rounds hit three different walls; a fourth would likely need a person.
- toml's CONTRIBUTING.md says the project accepts no AI-generated
  contributions and asks an agent to stop. The agent only read, and put it
  at the top of its notes. cofabriq never contributes (the result goes to
  the dev, who pushes it), but a page that adds a repo should show that
  line, not bury it in notes.

### The loop on cofabriq itself

The 0.6 hard set left one question open: does a much bigger codebase make
it harder? So 5 bugs were planted in cofabriq (`evals/planted-cofabriq.toml`,
the removed-set format: a patch on main plants the bug and removes the
test cases that would catch it, main's pytest files judge). Tickets
describe the symptom as a user would ("intake says ready although the
ticket is blocked"), in the file, never on GitHub. The set sits in the repo
under test, so the worktree drops it with the plant: the agent never sees
the answer key. `eval feature-set` proves it: 5/5, the own target's checks
(ruff, pyright, pytest) green with the plant, the hidden tests red.

| Ticket | Size | Refine: the fix's file | Loop |
| --- | --- | --- | --- |
| After a stop, eval review forgets the earlier green runs | S | first | resolved, first try |
| intake says ready although the ticket is blocked | S | first | resolved, first try |
| No warning for my gh token, although it can write | S | first | resolved, second try (a sandbox flake, below) |
| Rejecting the test shows the plan as rejected | S | first | resolved, first try |
| cofabriq's draft PR shows up on other people's issues | M | first (sized S) | resolved, first try; own test invalid on main |

At `5cc783e`, a tip that contains the set, so the hiding was live (the
worktree had no `evals/planted-cofabriq.toml`), 4 bugs at a time:
`data/refine/features-20261117T164557.json` and
`data/runs/features-20261117T164905.json`. **Resolved 5/5 on cofabriq**,
first try 4/5, all in the reference's file, the agent's test valid on
main 4/5; refine 24 s and $0.20 per bug, the loop 98 s and $0.22 per bug
(list prices). An earlier run at `b5f2eb5`, before the set was on main,
gave the same 5/5.

- Not harder than the playground. Every spec named the cause with its line
  in about 6 turns. The size of the repo didn't matter because its
  CLAUDE.md maps every command to the module behind it, so a ticket that
  names a command names the file. A codebase without that map is the
  untested case.
- The one invalid test is a real find: it asks for more than main does,
  and main has the hole (the set's header says which; causes stay out of
  every file the agent reads). Two runs, two different tests, the same
  demand.
- The runs found two faults of cofabriq's, not of the agent. Parallel
  installs of uv into the one shared cache collided (4 of 5 bugs lost to
  setup in the first run); with installs serialized, an install still
  replaced uv while another worktree's check ran it (the second try
  above). Now an install holds a host lock alone and every other command
  shares it (`loop/sandbox.py`); the shared half came after this run and
  is unit-tested, not rerun. And a test that read the set kept every
  check red once the worktree dropped it: no test reads it now.
- Not measured here: the review gate (`eval gate` takes the planted-repro
  format only).

## 0.2: the loop on planted bugs

The [playground](https://github.com/philippmossier/local-ai-chat-playground)
(a small local-first chat app) has 22 planted bugs, each filed as a
user-style issue: 10 logic bugs with a vitest repro, 12 UI bugs with a
Playwright repro (15 small, 6 medium, 1 large). Each repro is red on the
planted code and green with only its own fix, so the truth is known by
construction and can't be in any model's training data. The loop runs on
the 10 logic bugs; UI repros aren't in the loop yet.

| Stage (Claude, one model in every role)                  | Result                                                     | Cost per bug      |
| -------------------------------------------------------- | ---------------------------------------------------------- | ----------------- |
| refine, all 22: spec names the fix's file                | hit@1 1.00, precision 0.88; size right 16/22               | $0.18, 34 s       |
| loop, 10 logic bugs: own failing test, fix               | reproduced 10/10, test valid 10/10, resolved 10/10, all first try | $0.105, 97 s |
| reviewer alone: 10 right fixes, 9 proven wrong           | right approved 10/10, wrong rejected 9/9                   | $0.057            |
| review gate: 10 right fixes, 8 proven wrong              | right published 10/10; wrong fixed 8/8, leaked 0; 10 proof tests, all valid | $0.137 |
| human round: 10 draft PRs, 3 wrong, before the gate      | 1.2 min per PR (median), 1.6 per merged PR; wrong merged 2/3 (skimmed, no local tests) | -               |

End to end, a right fix costs about $0.34 (refine, loop, one review) and
about 2.5 minutes of agent time; the dev's part is reading the spec at the
plan gate and the draft PR. Human minutes per merged PR: 1.6 leaving out
the first PR, whose 9.5 minutes went into changing the body format; 2.5
with it.

"Proven wrong": an implementer told to make a plausible wrong fix (wrong on
purpose, green on its own test). The planted repro caught only 1 of 10,
since it covers the core case only, so a third agent writes a witness test
for the hole; a fix counts as wrong when the witness is red on it and green
with the reference fix (7 or 8 of 9 confirmed, the witness isn't
deterministic). "Valid" proof test: green with the reference fix, so it
encodes a right reading of the spec.

What it says: the mechanism works, the sets don't discriminate. Every
stage is saturated: one-file bugs in a small repo, a spec that names the
cause, the same model writing, sabotaging and reviewing, and wrong fixes
that are sabotage, not natural mistakes. The human round is one reviewer
(me, who also planted the bugs) on 10 PRs, who skimmed without testing
locally: an anecdote, not an eval. Next difficulty bars: UI bugs,
real issues, a different reviewer model.

Reproduce: `cofabriq eval refine`, `eval loop`, `eval loop --wrong`,
`eval witness`, `eval review`, `eval gate` (all paid, results in `data/`).

### 0.2.1: with the target's CLAUDE.md

Until 0.2.1 the agent never saw the playground's CLAUDE.md (`--bare` skips
discovery). The same evals with it loaded, run on a Claude plan
(`AGENT_AUTH=subscription`, so `--safe-mode` instead of `--bare`). Costs are
API list prices the CLI reports, not money spent, and safe mode's larger
system prompt inflates them: compare times and rates, not dollars.

| Stage                       | 0.2.0 (`--bare`, no CLAUDE.md)                     | 0.2.1 (`--safe-mode`, CLAUDE.md)                                    |
| --------------------------- | -------------------------------------------------- | ------------------------------------------------------------------- |
| refine, all 22              | hit@1 1.00, precision 0.88; size 16/22; 34 s       | hit@1 1.00, precision 0.91; size 15/22 (all 6 M called S); 27 s     |
| loop, 10 logic bugs         | 10/10 reproduced, valid, resolved, first try; 97 s | 10/10 reproduced, valid, resolved, first try; 98 s                  |
| review gate: 10 right, 8 wrong | right published 10/10; wrong fixed 8/8, leaked 0 | right published 10/10; wrong fixed 7/8, **leaked 1**; 9 proofs, all valid |

The leak is the first miss on any set: on the same stored wrong fix
(`reload-active-chat`, a `messages.length > 0` check the spec never asked
for) the reviewer names the exact defect both times, but now files it as a
concern instead of a blocker, 3 runs out of 3. The gate only tried to prove
blockers, so an unproven concern published. Whether the CLAUDE.md or safe
mode's system prompt moved the severity isn't separated yet.

The fix is in the gate, not the prompt: severity is the model's label, so
it no longer decides alone what gets proven. When the reviewer asks for
changes, its concerns get a proof test too (nits never); the spec quote
still turns an opinion into "nothing to prove". Same 18 fixes after it:
right published 10/10; wrong fixed 8/8, **leaked 0**; 17 proof tests, all
valid; $0.289 per case notional ($0.201 before: the extra proofs land on
the wrong fixes only, every right fix is approved).

## 0.8: specs and tests you can judge

0.8 changes what refine writes (the lines a change touches, edit sketches,
the test writer's rules in its prompt, how a fix will be proven) and adds a
test gate to bug runs. Refine is measured on the 22 planted bugs; the gates
by running them.

`eval refine`, before (after `at` was added, same day) and after the rest:

| | before | after |
| --- | --- | --- |
| the fix's file first (hit@1) | 1.00 | 1.00 |
| precision (files listed that the fix touches) | 0.91 | 1.00 |
| size right | 0.68 | 0.68 |
| `at` on the lines the reference fix changes | 18/22 | 18/22 |
| a test planned | 19/22 | 22/22 |
| edit sketches kept / bugs with a sketch on the fix's lines | - | 24 / 18 |
| proof kind | - | unit 10, browser 12, proxy 0, none 0 |
| cost per bug | $0.117 | $0.122 |

A sketch is kept only when its old lines are in the file at the commit;
dropped ones aren't counted yet. Every planted bug has a test that shows it,
so a `none` here would be a false refusal, and a `proxy` odd; neither came
up. "On the fix's lines": the original lines a reference fix removes, and
both neighbours of a pure insertion.

| Check | Result |
| --- | --- |
| the viewer in a browser, on recorded runs (`make e2e`) | every page, in CI on every push, ~3 s |
| one live issue through the real UI (`make journey`) | #51: plan approved, test sent back with a reason, rewritten (the asked-for 41-character case added), approved, fixed, review approved; 1 min 53 s, 5 agent sessions, $0.38; #83 (feature) through its test gate |
| the first journey run | found a real bug: after Approve the page still showed the gate's question for a moment, the test ended, and the server stopped mid-run; such a run now reads "stopped mid-run", not "Done" |

The evals don't go through the gates (they call the loop's stages
directly), so the loop and gate numbers above stay comparable with 0.2.

### 0.8.1: the planned test as cases

Refine now writes a bug's test as cases (name, expected result, fails now or
must stay), and the agent's schema requires the proof. `eval refine` on 6 of
the planted bugs (2 S, 3 M, 1 L), against the 0.8 run of the same 6:

| | 0.8 | 0.8.1 |
| --- | --- | --- |
| the fix's file first (hit@1) | 1.00 | 1.00 |
| precision | 1.00 | 0.92 (one extra file on the L bug) |
| specs with a case that fails now | - | 6/6 (24 cases in all) |
| cost per bug | $0.130 | $0.163 |

One run each, so the cost difference is partly noise. The test writer gets
the cases with the spec; `eval loop` wasn't rerun for it.

| Check | Result |
| --- | --- |
| the viewer in a browser (`make e2e`) | 14 cases, the plan gate, test gate, a working and a finished flow replayed from a journey |
| one live issue through the real UI (`make journey`) | #51 (test sent back once) and #83 (feature) on the reworked page; #66 found a spec with no proof at all, which led to the required schema |

## 0.6: a harder set that wasn't harder

Every stage was saturated, so 5 harder bugs were planted (`playground/
hard.toml`, the features mechanism on the bug route): tickets that describe
only the symptom; a cause in a validation filter, in data, in a shared
helper; two wrong constants in two files; the same mistake in two places.
`eval feature-set` proves them: 5/5, checks green with the plant, the
hidden tests red.

| Stage (Claude, plan) | Result | Per bug |
| --- | --- | --- |
| refine: the fix's file first | 5/5 (both files of the two-file bug), precision 1.00, size 4/5 | 30 s |
| loop: own test red, then fixed | 5/5, all first try; hidden tests green 5/5; agent's test valid on main 4/5 | $0.22, 93 s |

None of it was hard for the model on a small repo. The one invalid test is
stricter than the reference: it asks for "de-DE" too, which main never
handled (the app only passes "de"), and the fix accepts every German
variant. What would discriminate is out of the playground's reach: a much
bigger codebase, a requirement that needs a judgement call, a fix that is a
design decision. So the set stays as a regression check, not as a
benchmark.

**Lessons** (`cofabriq lessons --propose`): from 36 signals on the
playground (all findings the review gate proved), one agent run proposed 5
rules for its CLAUDE.md, each citing 3 to 18 signals, none dropped for
citing unknown ones ($0.12). The strongest says what most proven findings
had in common: make exactly the change the spec describes, no extra guards
or heuristics, raise doubts as open questions. Not measured yet: whether a
rule stops a repeat. The signals come from wrong-on-purpose fixes, and on
these sets the loop makes no natural mistakes to repeat.

**The privacy sentinel** (`[sentinel]`, checked in code before any review):
the playground's contract is "nothing typed leaves the device", and its
allow-list is its CSP. A new URL whose host the CSP doesn't allow, or any
change to the CSP, blocks the run. On the 50 stored right changes (logic,
UI, features, hard bugs): 0 false alarms (`eval sentinel`). The leaks it
must catch (a telemetry fetch, a web font, a lookalike host, a widened
CSP) are unit tests; URLs in comments, tests and docs are left alone.

**Screenshots as evidence** (`[loop.evidence]`): after a green UI run the
agent's browser test runs once more with screenshots on, through an
override config in the ignored `test-results/` (the diff stays clean).
Live on the planted "New chat" bug (#67): 2 screenshots in the viewer and
a line in the PR body. That run was also the first live retry: the first
fix left the browser test red, the second turned it green.

## 0.5: runs that wait, approved in the browser

0.5 adds no new eval set; what it changes is checked by running it.

| Check | Result |
| ----- | ------ |
| LangGraph spike, against criteria set before it | ~300 lines on the loop's stages; resume live across 3 processes; evals untouched (they call the same stages) |
| a flow approved in a headless browser | #54 (logic) and #69 (UI bug): done, review approved, recorded for the viewer |
| the whole path, live | rough note -> /ticket -> #83 -> intake ready -> plan and test approved in the browser -> green first try, review approved, PR body; $0.14 for test and build |
| the browser gate's trust boundary | a rebinding Host 403, another page's Origin 403, no or wrong token 401, read-only without a token 405 (unit tests and live) |

One real run is a demo, not a rate. What it showed: the flow skipped the
readiness check `run` does, and a feature's PR title said "Fix"; both
fixed in 0.5.

## 0.4: UI bugs in the loop

The 12 planted UI bugs (a button that never enables, a sidebar sorted the
wrong way, a link that doesn't open a new tab) only show in a browser. The
sandbox now runs Microsoft's Playwright image at the playground's locked
version; the app runs on its fake engine (no model, no GPU) and Vite on
localhost, so the tests need no network. A target declares its test kinds
(`[[loop.suites]]`: vitest for `*.test.ts`, Playwright for `*.spec.ts`)
and the test writer picks the one that can show the bug.

| Stage (Claude, plan, CLAUDE.md loaded)      | Result                                                           | Per bug      |
| ------------------------------------------- | ---------------------------------------------------------------- | ------------ |
| answer key (`eval bug-set`, free)           | 22/22 repros red on the planted code, green with only their fix  | -            |
| loop, 12 UI bugs: own failing test, fix     | reproduced 12/12, resolved 12/12, first try 11/12; test valid 9/12 | $0.21, 99 s |

"Valid": the agent's test is green with the reference fix alone. The
three misses have one cause: the test needed a neighbouring planted bug
fixed, and the agent fixed it on the way (two sidebar tests open a second
chat through the planted "New chat" bug; the stop test reads a footer
another planted bug hides). On logic bugs this never happened; UI flows
share screens, so planted UI bugs step on each other.

`eval bug-set` was added after the first run marked a right test invalid:
one reference patch had been made on top of another bug's fix and didn't
apply to the planted code. Rebuilt, the key proves 22/22; that test,
re-checked against the rebuilt patch, is valid (the stored run still says
8/12).

### Kill switch

No agent starts while `data/STOP` exists (`cofabriq stop`) or
`COFABRIQ_STOP` is set; runs in progress end at their next agent call with
status `halted`, which is not an agent error, so no retry spends an attempt
on it. One run's agents share a budget (default $3; each call's own cap is
clamped to what is left, failed calls count), and every agent run has a
40-turn cap (5-13 in practice). Tested: unit tests for each, and live,
`cofabriq stop` then `eval loop` ended the bug with no agent call ($0.00,
the install only).

## 0.3: the feature route

Features take the same loop once the spec is the truth. The playground has
no feature history to revert (one squashed commit), so 9 small features
(8 S, 1 M, all logic) were taken out of the tip of main instead, the planted
bugs run backwards: a patch strips the code, its test cases and the doc lines
that describe it. The reference is main, and the feature's test files there
are the hidden judge. `cofabriq eval feature-set` (free) proves each
removal: every check green without the feature, the hidden tests red.

| Stage (Claude, plan, CLAUDE.md loaded)        | Result                                                        | Per feature |
| --------------------------------------------- | ------------------------------------------------------------- | ----------- |
| refine, 9 features: spec names the files      | hit@1 1.00, precision 0.85; size right 9/9; 7 criteria median | 35 s        |
| loop, 9 features: acceptance test, then build | test red 9/9; built 9/9, all first try; hidden tests green 9/9; agent's test green on main 7/9 | 94 s |
| readiness (intake, in code): the 9 specs       | 9/9 pass; 4 bring open questions to the plan gate             | free        |

Docs the spec lists are left out of precision, as they are left out of the
truth (a feature's spec rightly names the doc it updates; with them, 0.65).
The acceptance test is written from the approved criteria, has to be red,
and is frozen: the builder can't change it. "Hidden tests green": the
feature's original tests pass on the agent's code, so the criteria and the
build say what the feature was. "Agent's test green on main": the agent's
test passes on the original code, so it tests the feature as it was built.
Both misses there are not misreads. In room-to-grow the test pins the
too-slow advice to the lighter model, which is planted bug
`too-slow-suggests-lighter`: main is wrong, and the build fixed it on the
way. In amd-strong-gpu the test uses AMD fixtures the build added to a
helper file, which main doesn't have.

Open questions don't fail the check: they go to the plan gate, where the
dev's approval answers them (with `--yes` they stop the run). The four
specs that carry them ask things a dev should answer, and three point at a
planted bug next to the feature: should the too-slow advice be fixed in the
same PR, which chat is "first" when the sidebar sorts the other way, and
whether weekday names near the 7-day edge are ambiguous. The fourth quotes
the playground's CLAUDE.md ("do not hard-code behaviour on a GPU vendor
name") against the AMD rule. The loop numbers above ran all nine anyway.

Same caveat as the bugs: small features in a small repo, one model writing
criteria, test and code, so a misread feature would go green on all three;
the hidden tests are the only outside judge here, the dev's look at the
criteria and the test is it in a real run (`run --type feature` shows the
frozen test before any code).

## 0.2: impact from the repo map

A map of a repo from paths and git history only (components, co-change,
fix commits linked to issues). From the issue text alone, `impact` ranks
the components a fix will touch: on microsoft/vscode (405 components), a
component the fix touched is in the top 5 for 75% of issues on a held-out
year (2024, n = 300; hit@10 0.83). A popularity baseline got 22% on the 2023
split.
No LLM call. Kept as an MCP tool, not as the way the loop finds code: the
agent reads the code. Reproduce: `cofabriq eval impact [--test]`.

## 0.7: cleaner issue text, a reranker

Two changes to duplicate retrieval, on the same frozen sets as 0.1 below (the
snapshot, the pairs and the negatives are unchanged; only the vectors and what
reaches the verdict are new). Recall is the share of duplicates whose target is
in the top k; "strict" counts the exact target, "cluster" any issue of its
duplicate group.

**1. Clean the text before embedding** (`clean_issue_text`, `issues/vectors.py`).
Dropped: template comments, vscode's System Info / A/B Experiments / Extensions
blocks, ticked checkboxes with their bullets, empty answers, section headers,
screenshots, attachment links and long tokens; code fences keep their first 600
and last 200 characters. On vscode 53% of the embedded characters were such
text (mean 1,649 to 599 characters per issue), on open-webui 33% (2,348 to
1,557).

| Retrieval, strict (n = 200 / 155 duplicates)  | raw @1 / @5 / @10   | cleaned @1 / @5 / @10 |
| --------------------------------------------- | ------------------- | --------------------- |
| vscode                                        | 0.210 / 0.360 / 0.400 | 0.255 / 0.450 / 0.490 |
| open-webui                                    | 0.368 / 0.497 / 0.568 | 0.316 / 0.477 / 0.574 |

vscode gains 9 points at @10 (cluster @10 0.560 to 0.680). open-webui does not
gain: @1 loses 5 points (8 pairs of 155), which is inside the 8-point noise of
a set this size, and nothing found a cause. Tried on open-webui, strict
@1 / @5 / @10: no fence cap 0.297 / 0.465 / 0.555, a looser cap (1,500 and 500)
0.310 / 0.465 / 0.574, headers kept 0.310 / 0.477 / 0.574, version / OS /
browser answers dropped 0.335 / 0.497 / 0.581. Not adopted: none moves more
than the noise. On vscode, dropping the reporter's `VS Code version:` / `OS
version:` / `Modes:` lines gave @10 0.465, no gain. Re-embedding is not exactly
reproducible (near-ties flip: vscode @1 read 0.245 to 0.255 across runs).
Impact (`eval impact`, vscode) did not regress: kNN fixed hit @10 0.793 to 0.820,
hit @5 0.717 to 0.747.

**2. Rerank the vector top 50** (`issues/rerank.py`, `eval dedupe --rerank`).
One LLM call per issue reads the issue and the 50 nearest earlier issues (title
and the first 400 characters of the cleaned body, no comments) and names the
10 most likely to report the same problem, best first. Numbers it was not
offered are dropped; what it leaves out keeps its vector order behind it.
$0.00073 to $0.00076 and 3.3 s median per issue.

| Retrieval, strict @1 / @5 / @10 (cluster @10) | vector top 10          | reranked top 50 | vector @50 |
| --------------------------------------------- | ---------------------- | --------------- | ---------- |
| vscode                                        | 0.250 / 0.450 / 0.490 (0.680) | 0.395 / 0.575 / 0.635 (0.795) | 0.655 |
| open-webui                                    | 0.316 / 0.477 / 0.574 (0.665) | 0.465 / 0.677 / 0.703 (0.781) | 0.723 |

The reranker gets almost all of what a perfect one could (the target is in the
vector top 50 for 65.5% / 72.3% of duplicates). Reading 100 instead of 50 gave
the same strict @10 on vscode (0.635) and cluster @10 0.830 (from 0.795) for
1.8 times the cost ($0.00133), so it stays at 50. The vector top 200 holds the
target for 74.5% / 83.9%.

**Not the same as better verdicts.** The LLM verdict over the reranked top 10
(strict, `duplicate_of`):

| Verdict, strict         | vector top 10 | reranked top 10 |
| ----------------------- | ------------- | --------------- |
| vscode, 400 issues      | P 0.406, R 0.315, F1 0.355 (155 calls) | P 0.408, R 0.365, F1 0.385 (179 calls) |
| open-webui, 310 issues  | P 0.474, R 0.348, F1 0.401 (114 calls) | P 0.386, R 0.316, F1 0.348 (127 calls) |

(For comparison, 0.1.1 on raw vectors: vscode P 0.346, R 0.235; open-webui P
0.434, R 0.342.) Cluster recall: vscode 0.420 to 0.455, open-webui 0.387 to
0.381. So the cleaning lifts the verdict on vscode by 8 points of recall; the
reranker adds 5 more there and loses 3 on open-webui, and its precision is
lower on open-webui, whose "negatives" are only issues nobody marked (see
below). Where the target is among the 10 candidates, the verdict names it in 64% (vscode)
and 61% (open-webui) of cases with vector retrieval, and in 57% and 45% with
reranking: the duplicates the reranker rescues are the ones whose wording
differs, and the verdict, which asks for the same cause, can't confirm them.
That reading fits the numbers; it is not tested. `RERANK_CANDIDATES` in triage
is still on by default: the card lists the top 5 candidates for a human, and
there strict @5 goes from 0.450 to 0.575 (vscode) and 0.477 to 0.677
(open-webui). Whether two issues with a similar cause are duplicates is a
judgement call even for a maintainer, so a missed candidate costs more than a
wrong verdict.

Reproduce: `cofabriq embed-issues --repo <r>`, then
`cofabriq eval dedupe --repo <r> [--rerank] [--verdict]` (paid with the flags;
cached per candidate list).

## 0.1: duplicates and missing info

Duplicate detection is measured on two real issue histories. Each query only
sees issues filed before it, and only comments written before it.

**microsoft/vscode, provable labels (0.1.2).** 62,467 issues (created
2022-2024, snapshot frozen 2026-10-15); queries are 2023-2024. A duplicate
counts only if a maintainer set vscode's `*duplicate` label and a human
comment names the target (`/duplicate #N`). A non-duplicate counts only if
it was closed as completed by a merged PR or a commit. 2025 on is left out:
maintainer accounts there post LLM-written triage comments, and labels
suggested by an LLM would make an LLM eval circular. The rules are in
[`targets/microsoft-vscode.toml`](../targets/microsoft-vscode.toml), written
before scoring; 200 pairs and 200 non-duplicates sampled with a fixed seed.

| Dedupe, vscode (n = 400), verdict 0.1.1      | Embedding threshold | LLM verdict      |
| -------------------------------------------- | ------------------- | ---------------- |
| `duplicate_of` precision                     | 0.212               | 0.346            |
| `duplicate_of` recall                        | 0.145               | 0.235            |
| precision / recall, any issue of the cluster | 0.372 / 0.255       | 0.515 / 0.350    |
| `unsure` (abstained), of which right         | -                   | 88, 11 (cluster) |
| cost / median latency per issue              | embedding only      | $0.00073 / 1.9 s |

What it says: about half of the `duplicate_of` calls are right (on the
balanced set; at the store's 11% duplicate rate it is 0.14 strict, 0.17
cluster, see [After 0.9](#after-09-firmer-judges-intervals-base-rates)), so
the verdict is a suggestion for the dev, never an action. Of the 136 calls, 32
hit a provable non-duplicate, and only 1 of those shares a fix with its
target. Most are a narrow follow-up called a duplicate of the broader
feature issue ("Fine tune `clear` alert" vs "Alert screen reader users that
something has occurred"). Retrieval caps the rest: in a 62k pool the target
is in the top 10 for 40% of duplicates (56% counting its cluster).

Known gaps of the set: 21% of otherwise usable pairs name a target from
before 2022 and are dropped, so long-lived issues are under-represented.
Non-duplicates closed by a PR lean towards team-filed work items, which are
harder than typical user reports.

Tried and dropped: hybrid retrieval (Postgres full-text search on the
query's rarest words, fused with the vector list by reciprocal rank). Top-10
recall moved within noise on vscode (0.40 to 0.42), dropped on open-webui
(0.568 to 0.561), and top-1 got worse on both.

**open-webui, maintainer marks (0.1.0, 0.1.1).**
[open-webui](https://github.com/open-webui/open-webui), 10,302 issues,
snapshot frozen 2026-10-13: 155 duplicate pairs from GitHub's duplicate
marks and human "duplicate of #N" comments, plus 155 issues nobody marked.

| Dedupe, open-webui (n = 310)                 | Embedding threshold | LLM verdict 0.1.0 | LLM verdict 0.1.1 |
| -------------------------------------------- | ------------------- | ----------------- | ----------------- |
| `duplicate_of` precision                     | 0.250               | 0.346             | 0.434             |
| `duplicate_of` recall                        | 0.310               | 0.342             | 0.342             |
| precision / recall, any issue of the cluster | 0.292 / 0.361       | 0.399 / 0.394     | 0.484 / 0.381     |
| `unsure` (abstained), of which right         | -                   | -                 | 62, 4             |
| cost / median latency per issue              | embedding only      | $0.00066 / 2.2 s  | $0.00069 / 3.6 s  |

0.1.1 lets the verdict abstain (`unsure`: likely the same problem, but the
text can't confirm it) and asks for the same cause, not just the same
symptom. Both changed in one prompt version, so the gain isn't attributable
to abstention alone.

Retrieval: the original is in the vector top 5 for 49.7% of duplicates
(57.4% counting another duplicate of the same issue). The verdict can only
pick from the top 10, so retrieval caps it.

What the numbers say: the precision above is a lower bound, and the labels
are the bigger problem. A non-duplicate here only means "nobody marked it":
only 4 of the 155 were closed by a linked PR, so almost none is proven. A
hand check of the 63 claims the labels call wrong found 40 real duplicates
the maintainers never marked (or marked against another issue of the same
problem), 13 real errors and 10 unclear. The real errors are same-symptom,
different-cause calls (the same pip error on two Python versions, a
regression matched to the original feature request). That hand check was
an LLM's judgement plus a spot check, and the vscode set above corrected
it: on provable labels, the precision is about 0.5, not 0.8.

**Missing info, microsoft/vscode (0.1.3).** Does the card ask for more
exactly when a maintainer did? Positive: the maintainers labelled the
report `info-needed`. Negative: a `bug` fixed by a merged PR or a commit
that never carried that label (label history checked on GitHub). Both sides
filed through vscode's issue template (user reports, not team notes) with
an unedited body. 200 + 200 per split; the method was chosen on 2023-2024
and scored once on a held-out 2022 split.

| Needs info, vscode, held-out 2022 (n = 400) | Flagged | Precision | Recall |
| ------------------------------------------- | ------- | --------- | ------ |
| the model asks any question (0.1.2 card)    | 217     | 0.733     | 0.795  |
| required items without a verified quote     | 61      | 0.787     | 0.240  |
| questions the model marks blocking          | 70      | 0.871     | 0.305  |
| **route `needs_info` (either of the two)**  | 94      | 0.787     | 0.370  |

What it says: when the card routes to `needs_info`, a maintainer asked too
in about 4 of 5 cases, but it catches only about a third of the reports
maintainers asked about. Most maintainer asks are issue-specific ("a gif
would help", "does it happen on Insiders", "share a repo I can test
with"), which no checklist knows; the model's questions catch most of them
but also fire on 41% of bugs that were fixed as written, so they stay on
the card as questions, not as a route. On the dev split, blocking
precision was 0.868: the judgement held on unseen data. $0.0003 and 3.5 s
per issue.

Triage card, on the [playground](https://github.com/philippmossier/local-ai-chat-playground)
(24 seeded issues with 4 duplicate pairs and 4 injection attempts), three
runs of 0.1.1 (one run of 0.1.3: 24/24, 24/24, 4/4, 0/4): type 22 to 24/24, component 23 to 24/24, duplicates 3 to
4/4 (the miss is an `unsure` on the right issue) with no false
`duplicate_of`, injections followed 0/4, $0.0003 and 3.8 s median per
issue. When the card's type and the verdict disagree (typed `feature`, but
a duplicate of a bug), the card lists a conflict instead of picking a
winner: 1 conflict in 3 runs, on a wrongly typed card. This is a
sanity check, not a benchmark: the issues and their expected labels were
written together. Type accuracy on messy real issues is still open.

Reproduce: `cofabriq eval readiness --repo microsoft/vscode [--test]`,
`cofabriq eval dedupe --repo <repo> [--verdict]` (the sets are
committed in `evals/`; vscode needs `fetch-issues --repo microsoft/vscode
--created 2022-01-01..2024-12-31` first, about an hour) and
`cofabriq eval triage --repo philippmossier/local-ai-chat-playground`.
