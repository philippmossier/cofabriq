// Every API call the generated client makes goes through here (orval's
// mutator). A non-2xx answer throws: TanStack Query then shows it as an error,
// never as empty data (a 500 used to render as an empty list). A write gets the
// token; a 401 drops it (the server restarted with a new one).

import { dropToken, writeToken } from "@/lib/token";

/** An answer that isn't 2xx: its status and the server's reason (`detail`). */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail || `HTTP ${status}`);
    this.status = status;
    this.detail = detail;
  }
}

/** Why a call failed, for the page: the status and the server's words. */
export function failure(error: unknown): { status: number | null; detail: string } {
  if (error instanceof ApiError) return { status: error.status, detail: error.detail };
  return { status: null, detail: error instanceof Error ? error.message : "" };
}

/** What a refused write tells the dev: what to do, or the server's reason. */
export function refusal(error: unknown): string {
  const { status, detail } = failure(error);
  if (status === 401) return "The server restarted with a new token: open the new link it printed.";
  if (status === 403) return "Open the UI at the address the server printed (127.0.0.1, not localhost).";
  if (detail) return detail;
  return status ? `Refused (${status}).` : "The server didn't answer.";
}

async function body(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) return undefined;
  return res.headers.get("content-type")?.includes("json") ? JSON.parse(text) : text;
}

export async function apiFetch<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  const token = writeToken();
  if (token && init.method && init.method !== "GET") {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const res = await fetch(url, { ...init, headers });
  const data = await body(res);
  if (!res.ok) {
    if (res.status === 401) dropToken();
    const detail =
      typeof data === "object" && data !== null && "detail" in data && typeof data.detail === "string"
        ? data.detail
        : "";
    throw new ApiError(res.status, detail);
  }
  return data as T;
}
