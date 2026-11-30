import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { LoaderCircle } from "lucide-react";
import { useState } from "react";
import { Route, useFlowStart } from "@/api/generated";
import { Button } from "@/components/ui/button";
import { refusal } from "@/lib/api-fetch";
import { refreshFlow } from "@/lib/flows";

/** Bug or feature (the route), then Start: on success the flow's page,
 * where refine runs live; a refusal says why. `again`: replace the issue's
 * ended flow, and refine reads why it ended. */
export function StartFlow({
  owner,
  name,
  ticket,
  canStart,
  again = false,
  route: initial = Route.bug,
}: {
  owner: string;
  name: string;
  ticket: string;
  canStart: boolean;
  again?: boolean;
  route?: Route;
}) {
  const [route, setRoute] = useState<Route>(initial);
  const navigate = useNavigate();
  const client = useQueryClient();
  const start = useFlowStart();
  const send = () =>
    start.mutate(
      { owner, name, ticket, data: { route, again } },
      {
        onSuccess: async () => {
          // the flow says "running" at once: don't wait for the page's next poll
          await refreshFlow(client, owner, name, ticket);
          void navigate({ to: "/flows/$owner/$name/$ticket", params: { owner, name, ticket } });
        },
      },
    );
  // pending, or started and on the way to the flow: never clickable twice
  const busy = start.isPending || start.isSuccess;
  // a 409 (a blocker, a flow already there) or a 503 (the repo not set up) says why
  const why = start.isError ? refusal(start.error) : "";
  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2">
        <select
          className="rounded-md border px-2 py-1 text-sm"
          value={route}
          onChange={(e) => setRoute(e.target.value as Route)}
          disabled={!canStart}
          title="feature: the spec gets acceptance criteria, a test gate before the build"
        >
          <option value={Route.bug}>bug</option>
          <option value={Route.feature}>feature</option>
        </select>
        <Button size="sm" disabled={!canStart || busy} onClick={send}>
          {busy && <LoaderCircle className="animate-spin" />}
          {start.isPending ? "Checking the issue…" : busy ? "Starting…" : again ? "Start again" : "Start"}
        </Button>
      </div>
      {why && <p className="text-xs text-destructive">{why}</p>}
    </div>
  );
}
