"use server";

import { refresh } from "next/cache";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import { call, isId, type Result, type S } from "@/lib/api";
import { myName, NAME_COOKIE } from "@/lib/name";

export type Said = { error?: string; done?: string };

const text = (form: FormData, key: string): string => String(form.get(key) ?? "").trim();

/** The name of the form, which is then remembered, or the one given before. */
async function acting(form: FormData): Promise<string> {
  const given = text(form, "user").slice(0, 100);
  if (!given) return myName();
  (await cookies()).set(NAME_COOKIE, given, { sameSite: "strict", maxAge: 60 * 60 * 24 * 365 });
  return given;
}

const NO_NAME: Said = { error: "Enter your name. It is written in the audit trail." };

async function send<T>(
  method: "POST" | "PUT",
  path: string,
  user: string,
  body?: unknown,
): Promise<Result<T>> {
  // A header holds only Latin-1, and names do not.
  if (/[^\x20-\xff]/.test(user)) {
    return { ok: false, status: 422, detail: "Use only Latin characters in the name." };
  }
  return call<T>(path, {
    method,
    headers: { "x-user": user, "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/** "1 234,56" as the API writes amounts. */
const amount = (typed: string): string => typed.replace(/\s/g, "").replace(",", ".");

export async function setName(_: Said, form: FormData): Promise<Said> {
  return (await acting(form)) ? {} : NO_NAME;
}

export async function review(_: Said, form: FormData): Promise<Said> {
  const user = await acting(form);
  if (!user) return NO_NAME;
  const id = text(form, "id");
  const reason = text(form, "reason");
  const approve = form.get("decision") === "approve";
  if (!isId(id)) return { error: "no such invoice" };
  if (!reason) return { error: "Give a reason. It is written in the audit trail." };
  const corrections: Record<string, string> = {};
  for (const key of ["supplier_id", "number", "issue_date", "currency"]) {
    const typed = text(form, key);
    if (typed) corrections[key] = typed;
  }
  for (const key of ["total_net", "total_vat", "total_gross"]) {
    const typed = amount(text(form, key));
    if (typed) corrections[key] = typed;
  }
  const answer = await send("POST", `/api/invoices/${id}/review`, user, {
    question: Number(form.get("question")),
    approve,
    reason,
    corrections,
  });
  refresh();
  if (!answer.ok) return { error: answer.detail };
  return { done: approve ? "Your approval was recorded." : "Your rejection was recorded." };
}

export async function resolve(_: Said, form: FormData): Promise<Said> {
  const user = await acting(form);
  if (!user) return NO_NAME;
  const id = text(form, "id");
  if (!isId(id)) return { error: "no such invoice" };
  const answer = await send<S["Resolved"]>("POST", `/api/invoices/${id}/resolve`, user, {
    attempt: Number(form.get("attempt")),
    day: text(form, "day"),
    reason: text(form, "reason"),
    entry_id: text(form, "entry_id") || null,
  });
  refresh();
  if (!answer.ok) return { error: answer.detail };
  return { done: `The ledger was accepted. The posting is now ${answer.data.state}.` };
}

export async function changeSettings(_: Said, form: FormData): Promise<Said> {
  const user = await acting(form);
  if (!user) return NO_NAME;
  const change: S["SettingsChange"] = {};
  if (form.has("mode")) change.mode = text(form, "mode") as S["Mode"];
  if (form.has("stop")) change.stop = text(form, "stop");
  if (form.has("kill_switch")) change.kill_switch = form.get("kill_switch") === "on";
  const answer = await send("PUT", "/api/settings", user, change);
  refresh();
  return answer.ok ? { done: "Saved." } : { error: answer.detail };
}

export async function setHolder(_: Said, form: FormData): Promise<Said> {
  const user = await acting(form);
  if (!user) return NO_NAME;
  const id = text(form, "id");
  if (!isId(id)) return { error: "no such invoice" };
  const held = form.get("held") === "true";
  const answer = await send("PUT", `/api/invoices/${id}/holder`, user, { held });
  refresh();
  return answer.ok ? {} : { error: answer.detail };
}

export async function crashDuringPosting(_: Said, form: FormData): Promise<Said> {
  const user = await acting(form);
  if (!user) return NO_NAME;
  const answer = await send<S["Crashing"]>("POST", "/api/demo/crash-during-posting", user);
  if (!answer.ok) return { error: answer.detail };
  redirect(`/reconciliation/${answer.data.id}`);
}
