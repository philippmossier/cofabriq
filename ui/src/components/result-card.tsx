import { Link } from "@tanstack/react-router";
import type { HandoffView, RunTrace } from "@/api/generated";
import { CopyButton, Loading } from "@/components/bits";
import { ThreePlaces } from "@/components/three-places";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { useRun, useTrace } from "@/api/generated";
import { parseDiff } from "@/lib/diff";
import { usd } from "@/lib/format";

/** The outcome in one sentence: the review gate's status, else the loop's. */
const OUTCOME: Record<string, string> = {
  approved: "Fixed: the test failed before the change and passes after it, and the reviewer approved.",
  unproven: "Fixed, with reviewer concerns no test could prove: they are listed in the draft PR.",
  blocked: "Blocked: the reviewer proved a problem with a failing test. No PR.",
  green: "Fixed: the test failed before the change and passes after it. No review ran.",
  escalated: "Not fixed in 3 attempts: a person takes it from here.",
  not_red: "The test passed on the current code: the bug didn't reproduce, so nothing was changed.",
  no_repro: "No failing test could be written for it, so nothing was changed.",
  setup_failed: "The target's install failed in the sandbox.",
  base_red: "A check already fails on the unchanged code (twice), so no agent started: fix the base first.",
  test_rejected: "You rejected the test, so nothing was built.",
  halted: "Stopped by the kill switch or the run budget.",
};

/** What a finished run did, at a glance: outcome, change, proof, review,
 * cost, and where the PR is. The sections below it have the detail. */
export function ResultCard({ t }: { t: RunTrace }) {
  const outcome = t.gate ?? t.status;
  const files = parseDiff(t.diff);
  const review = t.rounds.at(-1);
  const bad = ["blocked", "escalated", "setup_failed", "base_red", "halted"].includes(outcome);
  // an approval with open concerns is not a clean "fixed": they lead the card
  const open = (review?.findings ?? []).filter((f) => f.severity !== "nit");
  const title =
    outcome === "approved" && open.length > 0
      ? `Approved, with ${open.length} open concern${open.length === 1 ? "" : "s"}: read ${open.length === 1 ? "it" : "them"} before you trust the fix.`
      : (OUTCOME[outcome] ?? outcome);
  return (
    <Card className={bad ? "border-destructive/50" : open.length > 0 ? "border-amber-400" : "border-primary/40"}>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
      </CardHeader>
      <CardContent className="space-y-2 text-sm">
        {open.length > 0 && (
          <Row label="Concerns">
            <ul className="list-disc space-y-1 pl-4">
              {open.map((f, i) => (
                <li key={i}>
                  <code className="text-xs">
                    {f.path}
                    {f.line ? `:${f.line}` : ""}
                  </code>{" "}
                  {f.text}
                </li>
              ))}
            </ul>
          </Row>
        )}
        {files.length > 0 && (
          <Row label="Changed">
            {files.map((f) => (
              <div key={f.path}>
                <code className="text-xs">{f.path}</code>{" "}
                <span className="text-emerald-700">+{f.added}</span>{" "}
                <span className="text-destructive">−{f.removed}</span>
              </div>
            ))}
          </Row>
        )}
        {t.red && (
          <Row label="Proof">
            the agent's test failed on the unchanged code ({t.red.name}), then passed with the change
          </Row>
        )}
        {review && <Row label="Review">{review.summary}</Row>}
        {t.handoff && (
          <Row label="Take it">
            <TakeIt h={t.handoff} />
          </Row>
        )}
        <Row label="Cost">
          <Cost t={t} />
        </Row>
        <Row label="PR">
          {t.pr_url ? (
            <a href={t.pr_url} target="_blank" rel="noopener noreferrer" className="underline">
              {t.pr_url}
            </a>
          ) : bad || !t.pr_body ? (
            "none"
          ) : (
            <>
              not opened (dry run):{" "}
              <Link
                to="/runs/$file/$key"
                params={{ file: t.file, key: t.key }}
                hash="draft-pr"
                className="underline"
              >
                the draft PR body
              </Link>
            </>
          )}
        </Row>
      </CardContent>
    </Card>
  );
}

/** The change to take into your own folder: a branch to fetch from
 * cofabriq's copy, or the same commits as a patch. Says where it is and
 * that nothing was written to your folder. */
function TakeIt({ h }: { h: HandoffView }) {
  if (h.error) return <span className="text-destructive">no branch: {h.error}</span>;
  return (
    <div className="space-y-1.5" data-testid="take-it">
      <p>In your own folder:</p>
      <div className="flex items-start gap-2">
        <code className="flex-1 rounded bg-muted px-2 py-1 text-xs break-all">{h.fetch}</code>
        <CopyButton text={h.fetch} label="Copy the command" />
      </div>
      <p>
        or{" "}
        <a href={h.patch_url} download className="underline">
          download the patch
        </a>{" "}
        and run <code className="text-xs">git am &lt; the.patch</code>
      </p>
      <p className="text-xs text-muted-foreground">
        {h.commits === 2 ? "Two commits, the test first, " : "One commit, "}on <code>{h.branch}</code> in
        cofabriq's own copy. cofabriq wrote nothing into your folder: you push it yourself. After a rerun, the same
        command moves your branch to the new result, unless that branch has commits of yours.
      </p>
      <ThreePlaces clone={h.clone} />
    </div>
  );
}

/** One number for the whole run, the spec and every test sent back
 * included (its steps have each part); the record alone counts setup to
 * review, so it is the fallback for a run without steps. */
function Cost({ t }: { t: RunTrace }) {
  const q = useTrace(t.trace, {
    query: { enabled: !!t.trace, select: (r) => r.totals },
  });
  if (q.data) {
    return (
      <>
        {usd(q.data.cost_usd)} list price for the whole run: {q.data.agents} agent sessions, {q.data.turns} turns
        (per step in the steps)
      </>
    );
  }
  return <>{usd(t.cost_usd)} list price, setup to review</>;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[5rem_1fr] gap-2">
      <span className="text-muted-foreground">{label}</span>
      <div>{children}</div>
    </div>
  );
}

/** A flow's run record as a result card, with the link to all of it. */
export function FlowResult({ file, ticket }: { file: string; ticket: string }) {
  const q = useRun(file, ticket);
  if (q.isPending) return <Loading what="the result" />;
  if (!q.data) return null;
  return (
    <div className="space-y-2">
      <ResultCard t={q.data} />
      <Link
        to="/runs/$file/$key"
        params={{ file, key: ticket }}
        className="text-sm font-medium hover:underline"
      >
        The whole run: test, diff, review, draft PR →
      </Link>
    </div>
  );
}
