/** The stub's books: the invoices of ``data/`` in the states that the screens have to show. */

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { components } from "../../src/api/schema";

type S = components["schemas"];
export type Phase = S["Phase"];

type Fixture = {
  file: string;
  supplier: string;
  values: S["Values-Output"];
  checks: S["Check"][];
  xml: S["InvoiceDoc"] | null;
  page: S["InvoiceDoc"] | null;
  bindings: S["FieldBinding"][];
  orders: Pick<S["Orders"], "named" | "link">;
  request: S["PostingRequest"] | null;
  pages: S["PageSize"][];
};

export const fixtures: Fixture[] = JSON.parse(
  readFileSync(join(import.meta.dirname, "data/invoices.json"), "utf8"),
);

export type Invoice = {
  fixture: Fixture;
  detail: S["Detail"];
};

export type Books = {
  invoices: Map<string, Invoice>;
  settings: S["SettingsView"];
  ledger: Map<string, S["LedgerEntry"][]>;
  nextEvent: number;
};

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;

export const idOf = (file: string): string => createHash("sha256").update(file).digest("hex");
const ago = (milliseconds: number): string => new Date(Date.now() - milliseconds).toISOString();
const day = (milliseconds: number): string => ago(milliseconds).slice(0, 10);

export function dial(uncertified: boolean, differences: string[]): S["SettingsView"] {
  const stops = ["0.01", "0.02", "0.05"].map((alpha, i): S["DialStop"] => {
    const other = differences.length
      ? `no threshold is certified for this software: ${differences.join("; ")}`
      : uncertified && i === 0
        ? "calibration certified no threshold for this error rate"
        : "";
    return {
      alpha,
      delta: i === 0 ? "0.03" : "0.01",
      available: !other,
      threshold: other ? null : 3,
      reason: other,
      share: other ? null : "0.786",
      sample_size: other ? null : 1000,
    };
  });
  return {
    mode: "automatic",
    kill_switch: false,
    stop: uncertified ? "0.02" : "0.01",
    stops,
    valid: differences.length === 0,
    differences,
  };
}

export function event(
  books: Books,
  invoice: Invoice,
  actor: string,
  action: string,
  data: S["AuditEntry"]["data"],
  age = 0,
): void {
  invoice.detail.events.push({ id: books.nextEvent++, at: ago(age), actor, action, data });
}

export function posting(
  invoice: Invoice,
  state: S["PostingState"],
  changes: Partial<S["PostingRow"]> = {},
  age = 0,
): S["PostingRow"] {
  const request = invoice.fixture.request;
  if (!request) throw new Error(`${invoice.fixture.file} has no posting request`);
  const row: S["PostingRow"] = {
    state,
    label: state === "void" ? "not sent" : state,
    reference: request.reference,
    attempt: 1,
    erp_entry_id: null,
    detail: "",
    payload_hash: createHash("sha256").update(JSON.stringify(request)).digest("hex"),
    request,
    updated_at: ago(age),
    ...changes,
  };
  invoice.detail.posting = row;
  invoice.detail.orders.billed = request.order_numbers;
  invoice.detail.summary.posting_state = state;
  invoice.detail.summary.reference = request.reference;
  return row;
}

export function postingData(row: S["PostingRow"]): S["AuditEntry"]["data"] {
  return {
    business_key: row.request.business_key,
    reference: row.reference,
    attempt: row.attempt,
    payload_hash: row.payload_hash,
    erp_entry_id: row.erp_entry_id,
    detail: row.detail,
  };
}

export function entry(request: S["PostingRequest"], id: string): S["LedgerEntry"] {
  const { business_key, ...held } = request;
  void business_key;
  return { entry_id: id, day: day(0), ...held };
}

export function received(books: Books, fixture: Fixture, age: number, by = "demo"): Invoice {
  const id = idOf(fixture.file);
  const invoice: Invoice = {
    fixture,
    detail: {
      summary: {
        id,
        file_name: fixture.file,
        supplier: fixture.supplier,
        number: fixture.values.number ?? null,
        total: fixture.values.total_gross ?? null,
        currency: fixture.values.currency ?? null,
        phase: "reading",
        reason: "",
        received_on: day(age),
        received_at: ago(age),
        reference: null,
        since: ago(age),
        posting_state: null,
        holder: null,
        approved_by: null,
        held_by: null,
      },
      question: null,
      attempt: null,
      values: fixture.values,
      checks: fixture.checks,
      xml: fixture.xml,
      page: fixture.page,
      bindings: fixture.bindings,
      orders: { ...fixture.orders, billed: [] },
      posting: null,
      events: [],
      pages: fixture.pages,
    },
  };
  books.invoices.set(id, invoice);
  event(books, invoice, by, "uploaded", {}, age);
  event(books, invoice, "system", "received", { document: id, received_on: day(age) }, age);
  return invoice;
}

function decided(books: Books, invoice: Invoice, outcome: "approve" | "hold", age: number): void {
  const { checks } = invoice.detail;
  event(
    books,
    invoice,
    "system",
    "decided",
    {
      mode: "automatic",
      decision: {
        outcome,
        checks: checks.map(({ name, status, reason, fields }) => ({ name, status, reason, fields })),
        score: checks.filter((c) => c.status === "missing").length,
        threshold: 3,
        alpha: "0.01",
      },
    },
    age,
  );
}

export function phase(invoice: Invoice, next: Phase, reason: string, age = 0): void {
  Object.assign(invoice.detail.summary, { phase: next, reason, since: ago(age), held_by: null });
  invoice.detail.question = next === "awaiting_review" ? (invoice.detail.question ?? 1) : null;
  invoice.detail.attempt = next === "unresolved" ? (invoice.detail.posting?.attempt ?? 1) : null;
}

function ask(books: Books, invoice: Invoice, reason: string, age: number): void {
  decided(books, invoice, "hold", age + MINUTE);
  phase(invoice, "awaiting_review", reason, age);
  const holding = invoice.detail.checks.find((c) => c.reason === reason);
  invoice.detail.summary.held_by = holding?.name ?? null;
  event(books, invoice, "system", "asked", { kind: "review", question: 1, reason }, age);
}

/** The sentence the list shows: of the first failed check, else of a missing one. */
function held(invoice: Invoice): string {
  const by = (status: string) => invoice.detail.checks.find((c) => c.status === status)?.reason;
  return by("failed") ?? by("missing") ?? "the checks hold the invoice";
}

export function send(books: Books, invoice: Invoice, age: number, approvedBy?: string): void {
  const row = posting(invoice, "dispatched", {}, age);
  event(books, invoice, approvedBy ?? "system", "posting created", postingData(row), age);
  event(books, invoice, approvedBy ?? "system", "ready -> dispatched", postingData(row), age);
}

export function confirm(books: Books, invoice: Invoice, age = 0): void {
  const row = invoice.detail.posting;
  if (!row) return;
  const id = `ECR-${String(books.ledger.size + 1).padStart(6, "0")}`;
  const done = posting(invoice, "confirmed", { erp_entry_id: id, attempt: row.attempt }, age);
  books.ledger.set(done.reference, [entry(done.request, id)]);
  event(books, invoice, "system", "dispatched -> confirmed", postingData(done), age);
  phase(invoice, "posted", "posted", age);
  event(
    books,
    invoice,
    "system",
    "finished",
    { state: "posted", reason: "posted", reference: done.reference, erp_entry_id: id },
    age,
  );
}

export function newBooks(): Books {
  const books: Books = {
    invoices: new Map(),
    settings: dial(false, []),
    ledger: new Map(),
    nextEvent: 1,
  };
  const of = (number: string): Fixture => {
    const found = fixtures.find((f) => f.file.startsWith(number));
    if (!found) throw new Error(`no fixture ${number}`);
    return found;
  };

  for (const [number, age] of [["01", 7], ["02", 6], ["04", 5], ["09", 3]] as const) {
    const invoice = received(books, of(number), age * HOUR);
    decided(books, invoice, "approve", age * HOUR);
    send(books, invoice, age * HOUR - MINUTE);
    confirm(books, invoice, age * HOUR - 2 * MINUTE);
  }

  for (const [number, age] of [
    ["20", 40 * MINUTE],
    ["23", HOUR],
    ["15", 3 * HOUR],
    ["16", 5 * HOUR],
    ["22", 7 * HOUR],
    ["18", 27 * HOUR],
    ["17", 50 * HOUR],
  ] as const) {
    const invoice = received(books, of(number), age + 2 * MINUTE);
    ask(books, invoice, held(invoice), age);
  }

  const xml = received(books, of("08"), 2 * HOUR);
  ask(books, xml, "assisted mode", 2 * HOUR - MINUTE);

  const refused = received(books, of("10"), 30 * HOUR);
  decided(books, refused, "approve", 30 * HOUR);
  send(books, refused, 30 * HOUR);
  const rejected = posting(refused, "rejected", {
    detail: "FRS_BLOQUE: the supplier is blocked in the ERP",
  }, 29 * HOUR);
  event(books, refused, "system", "dispatched -> rejected", postingData(rejected), 29 * HOUR);
  const why = `the ERP refused the invoice: ${rejected.detail}`;
  phase(refused, "awaiting_review", why, 29 * HOUR);
  event(books, refused, "system", "asked", { kind: "review", question: 1, reason: why }, 29 * HOUR);

  const unknown = received(books, of("11"), 26 * HOUR);
  decided(books, unknown, "approve", 26 * HOUR);
  send(books, unknown, 26 * HOUR);
  const doubt = "no answer arrived, and the search did not find the entry";
  const unresolved = posting(unknown, "unresolved", { detail: doubt }, 25 * HOUR);
  event(books, unknown, "system", "dispatched -> unresolved", postingData(unresolved), 25 * HOUR);
  phase(unknown, "unresolved", doubt, 25 * HOUR);
  event(books, unknown, "system", "asked", { kind: "ledger", question: 1, reason: doubt }, 25 * HOUR);

  const twice = received(books, of("21"), 52 * HOUR);
  decided(books, twice, "approve", 52 * HOUR);
  send(books, twice, 52 * HOUR);
  const found = "the ledger holds two entries under this reference";
  const changes = { detail: found, erp_entry_id: "ECR-000090" };
  const discrepant = posting(twice, "discrepant", changes, 49 * HOUR);
  books.ledger.set(discrepant.reference, [
    entry(discrepant.request, "ECR-000090"),
    entry(discrepant.request, "ECR-000091"),
  ]);
  event(books, twice, "system", "dispatched -> discrepant", postingData(discrepant), 49 * HOUR);
  phase(twice, "discrepant", found, 49 * HOUR);
  event(books, twice, "system", "finished", { state: "discrepant", reason: found }, 49 * HOUR);

  return books;
}

/** A file that nothing has begun on, and one whose processing ended before the end. */
export function arrivals(books: Books): void {
  const [first, second] = fixtures.filter((f) => f.file.includes("spare") || f.file[0] === "0");
  if (!first || !second) throw new Error("two fixtures are needed");
  const waiting = received(books, { ...first, file: `new-${first.file}` }, MINUTE);
  phase(waiting, "reading", "received, not started yet", MINUTE);
  waiting.detail.values = null;
  waiting.detail.checks = [];
  const stopped = received(books, { ...second, file: `stopped-${second.file}` }, HOUR);
  event(books, stopped, "system", "ended before it started", {}, HOUR);
  phase(stopped, "gone", "the workflow of this invoice is gone", HOUR);
}
