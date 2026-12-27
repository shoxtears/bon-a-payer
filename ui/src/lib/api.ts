/** Reads and writes of the API. Server only: the browser never talks to the API itself. */

import "server-only";
import type { components } from "@/api/schema";

export type S = components["schemas"];

export type Result<T> = { ok: true; data: T } | { ok: false; status: number; detail: string };

const base = (): string => process.env.BAP_API_URL ?? "http://127.0.0.1:8200";

export function apiUrl(path: string): string {
  return `${base()}${path}`;
}

/** ``status`` 0 means that no answer came. */
export async function call<T>(path: string, init?: RequestInit): Promise<Result<T>> {
  let response: Response;
  try {
    response = await fetch(apiUrl(path), {
      cache: "no-store",
      signal: AbortSignal.timeout(30_000),
      ...init,
    });
  } catch {
    return { ok: false, status: 0, detail: `No answer from the API at ${base()}.` };
  }
  if (response.ok) {
    return { ok: true, data: (response.status === 204 ? null : await response.json()) as T };
  }
  const problem = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  const detail =
    typeof problem?.detail === "string" ? problem.detail : `the API answered ${response.status}`;
  return { ok: false, status: response.status, detail };
}

/** Every invoice, following the cursor. The list is newest first. */
export async function allInvoices(): Promise<Result<S["Summary"][]>> {
  const items: S["Summary"][] = [];
  let cursor: string | null = null;
  do {
    const query = new URLSearchParams({ limit: "100" });
    if (cursor) query.set("cursor", cursor);
    const page: Result<S["InvoiceList"]> = await call(`/api/invoices?${query}`);
    if (!page.ok) return page;
    items.push(...page.data.items);
    cursor = page.data.next_cursor;
  } while (cursor);
  return { ok: true, data: items };
}

export const isId = (value: string): boolean => /^[0-9a-f]{64}$/.test(value);

/** The demo's routes exist only in the demo. */
export async function isDemo(): Promise<boolean> {
  const found = await call<{ paths?: Record<string, unknown> }>("/api/openapi.json");
  return found.ok && "/api/demo/crash-during-posting" in (found.data.paths ?? {});
}
