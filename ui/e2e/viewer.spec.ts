import { readFileSync } from "node:fs";
import path from "node:path";
import { type Page, expect, test } from "@playwright/test";
import type { RepoSetup, RunStep, SetupPhase, SetupStep, StepTree } from "../src/api/generated.ts";

// The viewer on recorded runs of the playground (e2e/fixtures/data): what each page shows.
// Fixtures: #51 (approved, a two-part run with a plan gate), #8 (approved with two open
// concerns, a new test file), a gate eval, two eval spec runs of 2026-11-15 (the later one
// with sketches), the issue store.

const R51 = "philippmossier-local-ai-chat-playground-51-20261115T133809";
const R8 = "philippmossier-local-ai-chat-playground-8-20261115T155711";
const SPECS = "eval-20261115T152304";

const section = (page: Page, title: string) =>
  page.locator("section", { has: page.getByRole("heading", { name: title, exact: true }) });

test("the viewer opens on Issues, read-only without the gate's link", async ({ page }) => {
  await page.goto("/");

  await expect(page).toHaveURL(/\/issues$/);
  await expect(page.getByText("philippmossier/local-ai-chat-playground")).toBeVisible();
  await expect(page.getByText("Read-only here")).toBeVisible();
  const row = page.getByRole("row", { name: /#51 Chat title/ });
  await expect(row.getByRole("button", { name: "Start" })).toBeDisabled();
});

test("an issue opens in place, as text, before anything is paid for", async ({ page }) => {
  await page.goto("/issues");

  await page.getByRole("button", { name: /#51 Chat title/ }).click();

  await expect(page.getByTestId("issue-text")).toContainText("RAM and VRAM");
  await expect(page.getByText(/As last fetched .* Start reads it fresh/)).toBeVisible();
});

test("a local ticket is listed first, marked local, with no GitHub link", async ({ page }) => {
  await page.goto("/issues");

  const rows = page.getByRole("row");
  await expect(rows.nth(1)).toContainText("L1 Shift+Enter sends the message");
  const row = page.getByRole("row", { name: /L1 Shift\+Enter/ });
  await expect(row.getByText("local", { exact: true })).toBeVisible();
  await expect(row.getByRole("link", { name: "on GitHub" })).toHaveCount(0);
  await row.getByRole("button", { name: /L1 Shift\+Enter/ }).click();
  await expect(page.getByTestId("issue-text")).toContainText("Enter alone sends");
  await expect(page.getByText("As you wrote it: a local ticket, on this machine only.")).toBeVisible();
  await page.getByPlaceholder(/Search by number/).fill("l1");
  await expect(page.getByText("1 issues")).toBeVisible();
});

test("Import open issues: says which token, warns when it can write, asks above the cap", async ({ page }) => {
  const warning = "this token can write to your repositories (scope repo); cofabriq only reads";
  await page.route("**/api/github", (route) =>
    route.fulfill({ json: { source: "gh", can_write: true, warning } }),
  );
  const sent: unknown[] = [];
  await page.route("**/api/repos/philippmossier/local-ai-chat-playground/import", (route) => {
    const data = route.request().postDataJSON() as { confirm: boolean };
    sent.push(data);
    return route.fulfill({
      json: data.confirm
        ? { total: 120, written: 50, unchanged: 0, asked: false }
        : { total: 120, written: 0, unchanged: 0, asked: true },
    });
  });
  await page.goto("/#token=e2e");
  await page.goto("/issues");

  await expect(page.getByText("The newest 50, read with gh's login; cofabriq never writes to GitHub.")).toBeVisible();
  await expect(page.getByText(`Warning: ${warning}.`)).toBeVisible();
  await page.getByRole("button", { name: "Import open issues" }).click();
  await expect(page.getByText("120 open issues on GitHub: import the newest 50?")).toBeVisible();
  await page.getByRole("button", { name: "Import 50" }).click();
  await expect(page.getByText("Imported: 50 new or changed, 0 unchanged, of 120 open.")).toBeVisible();
  expect(sent).toEqual([
    { limit: 50, confirm: false },
    { limit: 50, confirm: true },
  ]);
});

test("a server error says so, never an empty list; a refused Start says why", async ({ page }) => {
  await page.route("**/api/runs", (route) =>
    route.fulfill({ status: 500, json: { detail: "Internal Server Error" } }),
  );
  await page.goto("/runs");
  await expect(page.getByText("Couldn't read the runs: Internal Server Error.")).toBeVisible();

  // a repo not set up any more: a 503 with the reason, not a 500 reading `Exit: `
  const why = "philippmossier/local-ai-chat-playground: not checked yet: uv run cofabriq repo check";
  let auth = "";
  await page.route("**/api/flows/philippmossier/local-ai-chat-playground/51/start", (route) => {
    auth = route.request().headers()["authorization"] ?? "";
    return route.fulfill({ status: 503, json: { detail: why } });
  });
  await page.goto("/#token=e2e");
  await page.goto("/issues");
  await page.getByRole("row", { name: /#51 Chat title/ }).getByRole("button", { name: "Start" }).click();
  await expect(page.getByText(why)).toBeVisible();
  expect(auth).toBe("Bearer e2e"); // every write gets the token in one place
});

test("Import open issues is off without a GitHub token", async ({ page }) => {
  await page.goto("/#token=e2e");
  await page.goto("/issues");

  await expect(page.getByText(/No GitHub token: set GITHUB_TOKEN/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Import open issues" })).toBeDisabled();
});

test("Write a ticket: the check lists the gaps, Save anyway saves it", async ({ page }) => {
  const sent: unknown[] = [];
  await page.route("**/api/tickets/philippmossier/local-ai-chat-playground", (route) => {
    const data = route.request().postDataJSON() as { anyway: boolean };
    sent.push(data);
    const missing = ["missing version: the version you used"];
    const saved = data.anyway
      ? { number: 2, ticket: "L2", source: "local", title: "x", state: "open", labels: [], comments: 0, updated_at: "2026-11-17T10:00:00Z", url: null, flow: null }
      : null;
    return route.fulfill({ json: { type: "bug", missing, cost_usd: 0.0004, saved } });
  });
  await page.goto("/#token=e2e");
  await page.goto("/issues");

  await page.getByRole("button", { name: "Write a ticket" }).click();
  const form = page.getByRole("form", { name: "write a ticket" });
  await expect(form).toContainText("never sent to GitHub");
  const check = form.getByRole("button", { name: "Check and save" });
  await expect(check).toBeDisabled(); // no title yet
  await form.getByPlaceholder(/Title/).fill("The copy button copies the question");
  await check.click();

  await expect(form.getByRole("status")).toContainText("Reads as a bug. Not saved, it lacks:");
  await expect(form.getByText("missing version: the version you used")).toBeVisible();
  await form.getByRole("button", { name: "Save anyway" }).click();
  await expect(page.getByText("Saved as L2: it is in the list below.")).toBeVisible();
  expect(sent).toEqual([
    { title: "The copy button copies the question", body: "", anyway: false },
    { title: "The copy button copies the question", body: "", anyway: true },
  ]);
});

test("Runs lists the runs on issues; the benchmark runs are under Evals", async ({ page }) => {
  await page.goto("/runs");

  await expect(page.getByRole("link", { name: "#51" })).toBeVisible();
  await expect(page.getByText(/Chat title is cut off .* · philippmossier/)).toBeVisible();
  await expect(page.getByRole("link", { name: "#8" })).toBeVisible();
  await expect(page.getByText("reload-active-chat-right")).toHaveCount(0);

  await page.getByRole("link", { name: "Evals" }).click();
  await page.getByRole("tab", { name: "gate" }).click();
  await expect(page).toHaveURL(/\/evals\?tab=gate$/);
  await expect(page.getByRole("link", { name: "reload-active-chat-right" })).toBeVisible();
});

test("an approval with open concerns leads with them", async ({ page }) => {
  await page.goto(`/runs/${R8}/8`);

  const card = page.locator('[data-slot="card"]', { hasText: "open concerns" });
  await expect(card.locator('[data-slot="card-title"]')).toHaveText(
    "Approved, with 2 open concerns: read them before you trust the fix.",
  );
  await expect(card.getByText("src/lib/engine/fake-worker.ts:44")).toBeVisible();
  // no answer key on a real issue: no judge verdicts in the header
  await expect(page.getByText("judge", { exact: true })).toHaveCount(0);
  // recorded before there was a branch to take: no row for it
  await expect(page.getByTestId("take-it")).toHaveCount(0);
});

test("Take it: a branch to fetch from cofabriq's copy, or the patch; your folder untouched", async ({ page }) => {
  await page.goto(`/runs/${R51}/51`);

  const take = page.getByTestId("take-it");
  const branch = "cofabriq/51-chat-title-is-cut-off-with-even-though-i";
  await expect(take.locator("code").first()).toHaveText(
    new RegExp(`^git fetch '?/.*/philippmossier-local-ai-chat-playground'? ${branch} && .* has commits of yours.* && git switch -C ${branch} FETCH_HEAD$`),
  );
  await expect(take.getByRole("button", { name: "Copy the command" })).toBeVisible();
  await expect(take).toContainText("Two commits, the test first");
  await expect(take).toContainText("cofabriq wrote nothing into your folder");

  const href = await take.getByRole("link", { name: "download the patch" }).getAttribute("href");
  const patch = await page.request.get(href!);
  expect(patch.headers()["content-disposition"]).toContain("attachment");
  expect((await patch.text()).match(/^Subject: \[PATCH \d\/2\]/gm)).toHaveLength(2);
});

test("the diff is per file, with line numbers and a new file marked", async ({ page }) => {
  await page.goto(`/runs/${R8}/8`);

  const test = page.locator("details", { hasText: "e2e/code-contrast.spec.ts" });
  await expect(test.getByText("new file")).toBeVisible();
  const css = page.locator("details", { hasText: "src/styles.css" }).last();
  await expect(css).toContainText("text-foreground");
  await expect(css.locator(".bg-red-50")).toHaveCount(2); // two lines replaced
  await expect(css.locator(".bg-emerald-50")).toHaveCount(4);
});

test("the step tree: two parts of the run, the wait at the gate, four levels", async ({ page }) => {
  await page.goto(`/runs/${R51}/51`);

  await expect(page.getByText("Run the flow")).toHaveCount(2);
  await expect(page.getByText(/waited .* for your answer at the gate/)).toBeVisible();

  await page.getByRole("tab", { name: "+ Data" }).click();
  await expect(page.getByText(/tokens: .* in/).first()).toBeHidden(); // a run before cache tokens
  await page.getByRole("button", { name: /what it got and gave/ }).first().click();
  await expect(page.getByText("update:").first()).toBeVisible();

  await page.getByRole("tab", { name: "+ Code" }).click();
  await expect(page.getByRole("link", { name: /build_stage · run\.py:\d+/ })).toBeVisible();

  await page.getByRole("tab", { name: "+ Why" }).click();
  await expect(page.getByText(/read-only agent/i).first()).toBeVisible();
});

test("a spec reads as a review: cause, change, proof, what to check", async ({ page }) => {
  await page.goto(`/evals?tab=specs`);
  await expect(page.getByRole("link", { name: "copy-button-under-answer" })).toHaveCount(2); // two runs
  await page.goto(`/specs/${SPECS}/copy-button-under-answer`); // the one without sketches

  await expect(section(page, "The cause")).toBeVisible();
  const change = section(page, "The change");
  await expect(change.getByText("the lines the change touches")).toBeVisible();
  await expect(change.getByRole("link", { name: /src\/components\/message\.tsx/ })).toBeVisible();
  // one file: its snippet opens by itself; the fixtures have no clone, and it says so
  await expect(change.getByText("Not in the local clone.").first()).toBeVisible();
  await expect(section(page, "Check these: where the agent guessed, what it couldn't answer")).toBeVisible();

  await page.getByRole("link", { name: "← Evals" }).click();
  await expect(page).toHaveURL(/\/evals\?tab=specs$/);
});

test("a spec's sketch shows the lines as they are and as proposed, labelled not run", async ({ page }) => {
  // the eval specs of 2026-11-15 19:03: refine asked for sketches, kept when old is in the file
  await page.goto("/specs/eval-20261115T190323/title-ellipsis");

  const change = section(page, "The change");
  await expect(change.getByText(/proposed by the agent, not run/)).toBeVisible();
  const sketch = change.locator("pre", { hasText: "TITLE_LENGTH" }).first();
  await expect(sketch.locator(".bg-red-50")).toContainText("flat.length < TITLE_LENGTH");
  await expect(sketch.locator(".bg-emerald-50")).toContainText("flat.length <= TITLE_LENGTH");
  await expect(sketch).toContainText("52"); // where old starts, found by cofabriq
});

test("in the agent's text a `span` is code and a fence stays as written", async ({ page }) => {
  // the spec as served, its problem replaced by text with both (regression: e5431b1)
  await page.route(`**/api/specs/${SPECS}/copy-button-under-answer`, async (route) => {
    const res = await route.fetch();
    const spec = await res.json();
    spec.problem = "Send x\n```\nprint(1)\n```\nand `inline` code.";
    await route.fulfill({ response: res, json: spec });
  });
  await page.goto(`/specs/${SPECS}/copy-button-under-answer`);

  const cause = section(page, "The cause");
  await expect(cause.locator("code", { hasText: "inline" })).toBeVisible();
  await expect(cause).toContainText("```");
  await expect(cause.locator("code", { hasText: "print(1)" })).toHaveCount(0);
});

// A flow lives in Postgres, which this server doesn't have: its API answers are replayed
// from the journey of 2026-11-15 (e2e/fixtures/flows), its steps and run from the fixtures.
const FLOW = "/flows/philippmossier/local-ai-chat-playground/51";

async function replayFlow(page: Page, fixture: string, change: Record<string, unknown> = {}) {
  const flow = {
    ...JSON.parse(readFileSync(path.join(import.meta.dirname, "fixtures", "flows", fixture), "utf-8")),
    ...change,
  };
  await page.route("**/api/flows/philippmossier/local-ai-chat-playground/51", (route) =>
    route.fulfill({ json: flow }),
  );
  await page.route("**/api/flows", (route) => route.fulfill({ json: [flow] }));
}

const progress = (page: Page) => page.getByRole("list", { name: "progress" });

test("a plan gate: where the flow is, what to check, the issue, the answer at hand", async ({ page }) => {
  // a longer report than the recorded one: three lines, then "show more"
  const body = `I asked "What is the difference between RAM and VRAM?" and the title is cut off.\n\n${"More detail. ".repeat(60)}`;
  await replayFlow(page, "plan-gate.json", { body });
  await page.goto(FLOW);

  // the question is the answer bar's label; the spec's summary is in the header
  const bar = page.getByRole("region", { name: "your answer" });
  await expect(bar.getByTestId("flow-state")).toHaveText(/^Approve the plan\?/);
  await expect(
    page.getByText("size S · 1 file to change · tests in 1 file · proven by a unit test · 3 things to check"),
  ).toBeVisible();
  await expect(progress(page).locator('[aria-current="step"]')).toHaveText(/Plan/);
  const issue = section(page, "The issue, as reported");
  await expect(issue.getByRole("link", { name: "GitHub" })).toHaveAttribute("href", /\/issues\/51$/);
  const clamped = (await issue.getByTestId("issue-text").boundingBox())!.height;
  await issue.getByRole("button", { name: "show more" }).click();
  expect((await issue.getByTestId("issue-text").boundingBox())!.height).toBeGreaterThan(2 * clamped);
  await expect(issue.getByTestId("issue-text")).toContainText("More detail. More detail.");
  await expect(issue.getByRole("button", { name: "show less" })).toBeVisible();
  const cause = section(page, "The cause");
  // the cause leads in two sentences, the evidence is one click away
  await expect(cause.getByText(/^The chat title is made by/)).toBeVisible();
  await expect(cause.getByText(/how the agent found it \(\d+ sentences\)/)).toBeVisible();
  await expect(cause.getByText(/checks only 100-character input/)).toBeHidden();
  // the planned test reads as one: the cases that fail now, the ones that must stay
  const proof = section(page, "The proof: a test written before any code, which must fail first");
  const red = proof.getByRole("listitem").filter({ hasText: "keeps a title of exactly 42 characters whole" });
  await expect(red).toContainText("✗");
  await expect(red).toContainText("fails now");
  await expect(proof.getByText("passes now, must stay")).toHaveCount(2);
  await expect(proof.getByText(/Add boundary cases/)).toBeHidden(); // the writer's notes, folded
  // the steps so far are context at a gate: one line, the tree folded
  await expect(page.getByText(/^Steps so far: \d+ agent sessions · .* · \$\d/)).toBeVisible();
  await expect(page.getByText("Refine: read the code, write a spec")).toBeHidden();
  // waiting for you: in the nav and the tab's title
  await expect(page.getByRole("link", { name: /Flows\s*1/ })).toBeVisible();
  await expect(page).toHaveTitle("(1) waiting · cofabriq");

  // the answer stays on screen at the end of a long page; read-only without the link
  await page.mouse.wheel(0, 20_000);
  await expect(bar).toBeInViewport();
  await expect(bar.getByRole("button", { name: "Approve", exact: true })).toBeDisabled();
  await expect(bar.getByText("Read-only here")).toBeVisible();
});

test("a sketch marks only the lines it changes", async ({ page }) => {
  // a one-line insert into a block, as refine sketched it for #71 (old and new both whole)
  const plan = JSON.parse(readFileSync(path.join(import.meta.dirname, "fixtures", "flows", "plan-gate.json"), "utf-8"));
  const edit = {
    old: "    } finally {\n      writingChat.current = null;\n      inFlight.current = null;",
    new: "    } finally {\n      setGenerating(false);\n      writingChat.current = null;\n      inFlight.current = null;",
    line: 285,
  };
  await replayFlow(page, "plan-gate.json", { files: [{ ...plan.files[0], edits: [edit] }] });
  await page.goto(FLOW);

  const sketch = section(page, "The change").locator("pre").first();
  await expect(sketch.locator(".bg-emerald-50")).toHaveCount(1);
  await expect(sketch.locator(".bg-emerald-50")).toContainText("setGenerating(false);");
  await expect(sketch.locator(".bg-red-50")).toHaveCount(0);
  await expect(sketch).toContainText("writingChat.current = null;"); // as context
});

test("a test gate: how it fails first, the plan folded, Write it again needs a reason", async ({ page }) => {
  await replayFlow(page, "test-gate.json");
  const answers: unknown[] = [];
  await page.route("**/api/flows/philippmossier/local-ai-chat-playground/51/answer", (route) => {
    answers.push(route.request().postDataJSON());
    return route.fulfill({ json: { started: true } });
  });
  await page.goto("/#token=e2e"); // the gate's link: the token goes to sessionStorage
  await page.goto(FLOW);

  await expect(page.getByTestId("flow-state")).toHaveText(/^Approve the test\?/);
  await expect(progress(page).locator('[aria-current="step"]')).toHaveText(/Test/);
  await expect(section(page, "How it fails on the unchanged code")).toContainText(
    "keeps a text of exactly 42 characters whole",
  );
  // approved already: folded, one click away
  await expect(page.getByText("The plan you approved")).toBeVisible();
  await expect(page.getByRole("heading", { name: "The cause" })).toBeHidden();

  const bar = page.getByRole("region", { name: "your answer" });
  const again = bar.getByRole("button", { name: "Write it again (2 left)" });
  await expect(bar.getByRole("button", { name: "Approve and freeze" })).toBeEnabled();
  await expect(again).toBeDisabled();
  await bar.getByRole("textbox", { name: "reason" }).fill("test the 43-character case too");
  await again.click();
  await expect.poll(() => answers).toEqual([
    { approve: false, reason: "test the 43-character case too", again: true },
  ]);
});

test("while it works: the part it is in, and the step running now", async ({ page }) => {
  // the test gate approved, the build under way: its recorded steps with the last one open
  const flow = JSON.parse(readFileSync(path.join(import.meta.dirname, "fixtures", "flows", "done.json"), "utf-8"));
  Object.assign(flow, { running: true, phase: "build", outcome: "tested", record: "" });
  await page.route("**/api/flows/philippmossier/local-ai-chat-playground/51", (r) => r.fulfill({ json: flow }));
  await page.route("**/api/flows", (r) => r.fulfill({ json: [flow] }));
  await page.route(`**/api/traces/${flow.trace}`, async (route) => {
    const res = await route.fetch();
    const tree = (await res.json()) as StepTree;
    const open = (s: RunStep | undefined): RunStep => Object.assign(s!, { status: "running", ms: null });
    const root = open(tree.steps.at(-1));
    const build = open(root.children.find((c) => c.title.startsWith("Build")));
    open(build.children[0]);
    await route.fulfill({ response: res, json: tree });
  });
  await page.goto(FLOW);

  await expect(page.getByTestId("flow-state")).toHaveText(/^Building the fix against your test/);
  await expect(progress(page).locator('[aria-current="step"]')).toHaveText(/Build/);
  await expect(page.getByText(/^Now: Build: fix the code against the test · Agent session: claude-/)).toBeVisible();
  await expect(page.getByRole("region", { name: "your answer" })).toHaveCount(0);
});

test("a finished flow: the result first, one cost, the PR body a click away", async ({ page }) => {
  await replayFlow(page, "done.json");
  await page.goto(FLOW);

  await expect(page.getByTestId("flow-state")).toHaveText("Done: approved");
  await expect(progress(page).getByText("Draft PR")).toBeVisible();
  await expect(progress(page).locator('[aria-current="step"]')).toHaveCount(0);
  const card = page.locator('[data-slot="card"]', { hasText: "Fixed:" }).last();
  await expect(card).toContainText(/list price for the whole run: \d+ agent sessions/);
  await expect(page.getByRole("region", { name: "your answer" })).toHaveCount(0);

  await card.getByRole("link", { name: "the draft PR body" }).click();
  await expect(page).toHaveURL(new RegExp(`/runs/${R51}/51#draft-pr$`));
  await expect(page.getByRole("heading", { name: /^#51 Chat title is cut off/ })).toBeVisible();
  await expect(page.getByRole("button", { name: "Copy", exact: true })).toBeVisible();
});

// Adding a repo: the API's answers replayed (a proposal is a paid agent run, a check
// minutes in podman); what the page shows at each phase, and what it sends.
const CONFIG = `# Proposed by \`cofabriq repo add\` for acme/app at abc1234 (claude, $0.31).
[clone]
path = "/home/dev/app"
branch = "main"

[loop]
image = "node:22"
install = "pnpm install --frozen-lockfile"
`;

function setup(phase: SetupPhase, steps: SetupStep[] = []): RepoSetup {
  return {
    repo: "acme/app",
    path: "/home/dev/app",
    clone: "/opt/cofabriq/data/clones/acme-app",
    phase,
    running: phase === "proposing" || phase === "checking",
    config: phase === "proposing" ? "" : CONFIG,
    citations: [
      { field: "install", value: "pnpm install --frozen-lockfile", source: ".github/workflows/ci.yml", quote: "run: pnpm install --frozen-lockfile", found: true },
      { field: "image", value: "node:22", source: "", quote: "", found: false },
    ],
    notes: "Left out e2e: it needs a database.",
    cost_usd: 0.31,
    steps,
    error: "",
    repairs_left: 2,
  };
}

test("Add a repo: a path in, the commands with their sources, edited, then checked live", async ({ page }) => {
  let now = setup("proposing");
  const sent: unknown[] = [];
  await page.route("**/api/repos/own", (route) => route.fulfill({ json: [now] }));
  await page.route("**/api/repos/add", async (route) => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ json: { repo: "acme/app" } });
  });
  await page.route("**/api/repos/acme/app/setup", (route) => route.fulfill({ json: now }));
  await page.route("**/api/repos/acme/app/check", async (route) => {
    sent.push(route.request().postDataJSON());
    now = setup("checking", [
      { name: "install", ok: true, output: "" },
      { name: "test", ok: null, output: "" },
    ]);
    await route.fulfill({ json: { repo: "acme/app" } });
  });
  await page.goto("/#token=e2e");
  await page.getByRole("link", { name: "Repos" }).click();

  // the three places, before anything is added
  await expect(page.getByTestId("three-places")).toContainText("cofabriq only reads it");
  await expect(page.getByTestId("three-places")).toContainText("GitHubnever written");
  await page.getByRole("textbox", { name: "path" }).fill("/home/dev/app");
  await page.getByRole("button", { name: "Add a repo" }).click();
  await expect(page).toHaveURL(/\/repos\/acme\/app$/);
  expect(sent[0]).toEqual({ path: "/home/dev/app", again: false, repair: false });
  await expect(page.getByRole("status")).toContainText("It changes nothing and runs nothing");
  await expect(page.getByTestId("three-places")).toContainText("/opt/cofabriq/data/clones/acme-app");

  // the proposal lands (the page polls while it runs): sources, notes, the file
  now = setup("draft");
  await expect(page.getByText("1 of 2 quoted from the repo, proposed for $0.31")).toBeVisible();
  const image = page.getByRole("row", { name: /^image/ });
  await expect(image).toContainText("unchecked");
  await expect(image).toContainText("no file says it: read it");
  await expect(page.getByRole("row", { name: /^install/ })).toContainText(".github/workflows/ci.yml");
  await expect(page.getByText("Left out e2e: it needs a database.")).toBeVisible();

  // an edit turns Check into Save and check; the edited text is what is sent
  const file = page.getByRole("textbox", { name: "target file" });
  await expect(file).toHaveValue(CONFIG);
  await file.fill(CONFIG.replace("node:22", "node:22.11"));
  await page.getByRole("button", { name: "Save and check" }).click();
  expect(sent[1]).toEqual({ config: CONFIG.replace("node:22", "node:22.11") });
  const steps = page.getByTestId("check-steps");
  await expect(steps).toContainText("install (the only step with network)");
  await expect(steps).toContainText("check test");

  // proven: off to Issues with this repo picked
  now = setup("proven", [
    { name: "install", ok: true, output: "" },
    { name: "test", ok: true, output: "" },
    { name: "canary vitest", ok: true, output: "" },
  ]);
  await page.reload();
  await expect(page.getByText("Proven: the install, every check, and a test that can fail.")).toBeVisible();
  await expect(page.getByRole("link", { name: /Write a ticket or import issues/ })).toHaveAttribute(
    "href",
    "/issues?repo=acme%2Fapp",
  );
});

test("a failed check shows what failed and goes back to the agent with it", async ({ page }) => {
  const failed = setup("failed", [
    { name: "install", ok: true, output: "" },
    { name: "types", ok: false, output: "src/a.ts(3,1): error TS2304" },
  ]);
  const sent: unknown[] = [];
  await page.route("**/api/repos/acme/app/setup", (route) => route.fulfill({ json: failed }));
  await page.route("**/api/repos/add", async (route) => {
    sent.push(route.request().postDataJSON());
    await route.fulfill({ json: { repo: "acme/app" } });
  });
  await page.goto("/repos/acme/app");

  await expect(page.getByText("check failed")).toBeVisible();
  await expect(page.getByTestId("check-steps")).toContainText("src/a.ts(3,1): error TS2304");
  await expect(page.getByRole("button", { name: "Check" })).toBeDisabled(); // read-only without the link

  await page.goto("/repos/acme/app#token=e2e");
  await expect(page.getByText(/2 of 2 left/)).toBeVisible();
  await page.getByRole("button", { name: "Propose again with this failure" }).click();
  await expect.poll(() => sent).toEqual([{ path: "/home/dev/app", again: false, repair: true }]);
});
