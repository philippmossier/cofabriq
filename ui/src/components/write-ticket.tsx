import { useQueryClient } from "@tanstack/react-query";
import { LoaderCircle } from "lucide-react";
import { useState } from "react";
import { getIssuesQueryKey, useTicketNew } from "@/api/generated";
import { Button } from "@/components/ui/button";
import { failure, refusal } from "@/lib/api-fetch";

/** A local ticket (L1, L2, ...): written here, kept in cofabriq's data/, never
 * sent to GitHub. A check reads it first and lists what is missing; it fills
 * nothing in. With gaps it is saved only on "Save anyway". */
export function WriteTicket({ owner, name, canWrite }: { owner: string; name: string; canWrite: boolean }) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [saved, setSaved] = useState("");
  const client = useQueryClient();
  const write = useTicketNew();
  const send = (anyway: boolean) =>
    write.mutate(
      { owner, name, data: { title, body, anyway } },
      {
        onSuccess: async (r) => {
          if (r.saved) {
            setSaved(r.saved.ticket);
            setTitle("");
            setBody("");
            setOpen(false); // the box closes, the line says where it went
            write.reset();
            await client.invalidateQueries({ queryKey: getIssuesQueryKey(owner, name) });
          }
        },
      },
    );
  const gaps = write.data && !write.data.saved ? write.data : null;
  const why = !write.isError
    ? ""
    : failure(write.error).status === 503
      ? "The server has no OPENAI_API_KEY: the check can't run."
      : refusal(write.error);
  if (!open) {
    return (
      <div className="flex items-center gap-3 text-sm">
        <Button size="sm" variant="outline" onClick={() => setOpen(true)} disabled={!canWrite}>
          Write a ticket
        </Button>
        {saved && <span className="text-muted-foreground">Saved as {saved}: it is in the list below.</span>}
      </div>
    );
  }
  return (
    <div className="space-y-2 rounded-md border p-3 text-sm" role="form" aria-label="write a ticket">
      <p className="text-muted-foreground">
        A local ticket stays on this machine (cofabriq's <code>data/tickets/</code>) and is never sent to GitHub.
        One check (about $0.001) says what is missing before it is saved; it fills nothing in.
      </p>
      <input
        className="w-full rounded-md border px-3 py-1"
        placeholder="Title: what is wrong, or what is wanted"
        value={title}
        maxLength={200}
        onChange={(e) => setTitle(e.target.value)}
      />
      <textarea
        className="h-32 w-full rounded-md border px-3 py-1 font-mono text-xs"
        placeholder={"Steps, what happens, what should happen (a bug)\nor what it should do, for whom (a feature)"}
        value={body}
        onChange={(e) => setBody(e.target.value)}
      />
      {gaps && (
        <div className="space-y-1" role="status">
          <p className="font-medium">Reads as a {gaps.type}. Not saved, it lacks:</p>
          <ul className="list-disc pl-5 text-muted-foreground">
            {gaps.missing.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </div>
      )}
      {why && <p className="text-destructive">{why}</p>}
      <div className="flex items-center gap-2">
        <Button size="sm" onClick={() => send(false)} disabled={!canWrite || !title.trim() || write.isPending}>
          {write.isPending && <LoaderCircle className="size-4 animate-spin" />}
          Check and save
        </Button>
        {gaps && (
          <Button size="sm" variant="outline" onClick={() => send(true)} disabled={write.isPending}>
            Save anyway
          </Button>
        )}
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>
          Close
        </Button>
      </div>
    </div>
  );
}
