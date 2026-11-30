import { useQueryClient } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { getIssuesQueryKey, getReposQueryKey, useGithubToken, useImportIssues } from "@/api/generated";
import { Button } from "@/components/ui/button";
import { failure, refusal } from "@/lib/api-fetch";

const LIMIT = 50;

/** The newest open issues from GitHub into cofabriq's store: read-only towards
 * GitHub. More open than the cap: it asks before importing the newest ones.
 * Says which token reads, and warns when that token could write. */
export function ImportIssues({ owner, name, canWrite }: { owner: string; name: string; canWrite: boolean }) {
  const client = useQueryClient();
  const access = useGithubToken().data;
  const run = useImportIssues();
  const send = (confirm: boolean) =>
    run.mutate(
      { owner, name, data: { limit: LIMIT, confirm } },
      {
        onSuccess: async (r) => {
          if (!r.asked) {
            await Promise.all([
              client.invalidateQueries({ queryKey: getIssuesQueryKey(owner, name) }),
              client.invalidateQueries({ queryKey: getReposQueryKey() }),
            ]);
          }
        },
      },
    );
  const done = run.data ?? null;
  const why = !run.isError
    ? ""
    : failure(run.error).status === 503
      ? "The server has no GitHub token."
      : refusal(run.error);
  const noToken = access !== undefined && access.source == null;
  return (
    <div className="space-y-1 text-sm">
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" variant="outline" onClick={() => send(false)} disabled={!canWrite || noToken || run.isPending}>
          {run.isPending && <LoaderCircle className="size-4 animate-spin" />}
          Import open issues
        </Button>
        <span className="text-muted-foreground">
          {noToken
            ? "No GitHub token: set GITHUB_TOKEN (read-only: Issues and Metadata) to import."
            : `The newest ${LIMIT}, read with ${access?.source === "gh" ? "gh's login" : "GITHUB_TOKEN"}; cofabriq never writes to GitHub.`}
        </span>
      </div>
      {access?.warning && <p className="text-destructive">Warning: {access.warning}.</p>}
      {done?.asked && (
        <div className="flex items-center gap-2" role="status">
          <span>
            {done.total} open issues on GitHub: import the newest {LIMIT}?
          </span>
          <Button size="sm" onClick={() => send(true)} disabled={run.isPending}>
            Import {LIMIT}
          </Button>
        </div>
      )}
      {done && !done.asked && (
        <p className="text-muted-foreground" role="status">
          Imported: {done.written} new or changed, {done.unchanged} unchanged, of {done.total} open.
        </p>
      )}
      {why && <p className="text-destructive">{why}</p>}
    </div>
  );
}
