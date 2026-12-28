/**
 * A stand-in for the API: ``node tests/stub/server.ts [port]``, Node only.
 *
 * It answers in the shapes of ``ui/openapi.json`` and refuses to start if it cannot.
 * ``POST /__stub/reset {"scenario": ...}`` starts the books again in one of the ``SCENARIOS``.
 */

import { createServer, type IncomingMessage, type ServerResponse } from "node:http";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import type { components } from "../../src/api/schema";
import {
  arrivals,
  confirm,
  dial,
  entry,
  event,
  fixtures,
  idOf,
  newBooks,
  phase,
  posting,
  postingData,
  received,
  send,
  type Books,
  type Invoice,
} from "./books.ts";
import { mismatches } from "./validate.ts";

type S = components["schemas"];

const SCENARIOS = [
  "default",
  "empty",
  "slow",
  "gone",
  "refused",
  "invalid",
  "uncertified",
  "stale",
  "no-demo",
  "erp-down",
  "arrivals",
] as const;
type Scenario = (typeof SCENARIOS)[number];

/** Made-up counts: the interface only shows the sentences of the API. */
const column = (
  name: string,
  ending: S["Ending"],
  invoices: number,
  verdict: string,
): S["WalkColumn"] => ({
  name,
  ending,
  steps: [
    { at: 0, by_erp: false, text: "Sends the invoice to the ERP. No answer comes back.", times: 1 },
    {
      at: 0.5,
      by_erp: false,
      text: "Looks in the ERP for the invoice: finds nothing.",
      times: 9,
      until: 6,
    },
    { at: 8, by_erp: true, text: "The ERP books the request it did not answer.", times: 1 },
  ],
  ledger: Array.from({ length: invoices }, (_, i) => ({
    number: `EC0000000${i + 1}`,
    invoice: "FA-000003",
    total: "28.80",
    currency: "EUR",
  })),
  verdict,
  matrix: "Booked twice in 7 of 11 runs of the full fault matrix, and in 1 of 2 with this late booking.",
});

const WALKTHROUGH: S["WalkthroughView"] = {
  intro: "An ERP is the accounting program that keeps the ledger. Here it books 8 seconds late.",
  columns: [
    column("No answer, so send it again", "twice", 2, "Booked 2 times. The program reports success."),
    column(
      "No answer, so look in the ERP first, then send again",
      "twice",
      2,
      "Booked 2 times. The program reports success.",
    ),
    column(
      "Bon à payer: sends once, then looks, and asks a person if it cannot tell",
      "asked",
      1,
      "A question to a person is open. The ledger holds the invoice once.",
    ),
  ],
  search: "Looking first is right when what the search shows is final.",
  ours: "Our program never sends a second time by itself.",
  recorded: "Recorded on 2026-01-01 (UTC) with commit 0000000.",
  counted: "Counts: reports/fault_matrix.json, run on 2026-01-01 with commit 0000000.",
};

const SLOW = 2500;
const PAGE = 3;

let scenario: Scenario = "default";
let books: Books = newBooks();
let timers: NodeJS.Timeout[] = [];

function reset(next: Scenario): void {
  scenario = next;
  timers.forEach(clearTimeout);
  timers = [];
  books = newBooks();
  if (next === "empty") books.invoices.clear();
  if (next === "arrivals") arrivals(books);
  if (next === "uncertified") books.settings = dial(true, []);
  if (next === "stale") {
    books.settings = dial(false, ["the code that decides differs", "the models differ"]);
    books.settings.mode = "assisted";
  }
}

const later = (milliseconds: number, work: () => void): void => {
  timers.push(setTimeout(work, milliseconds));
};

function json(response: ServerResponse, status: number, body: unknown, schema?: string): void {
  if (schema) {
    const found = mismatches(body, schema);
    if (found.length) {
      console.error(found.slice(0, 10).join("\n"));
      response.writeHead(500).end(JSON.stringify({ detail: `stub: ${found[0]}` }));
      return;
    }
  }
  response.writeHead(status, { "content-type": "application/json" }).end(JSON.stringify(body));
}

const problem = (response: ServerResponse, status: number, detail: string): void =>
  json(response, status, { detail }, "Problem");

async function body<T>(request: IncomingMessage, schema: string): Promise<T | string> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) chunks.push(chunk as Buffer);
  const value: unknown = JSON.parse(Buffer.concat(chunks).toString() || "{}");
  const found = mismatches(value, schema);
  return found.length ? found.join("; ") : (value as T);
}

/** The worker dies after the booking left, comes back and finds one entry. */
function crash(user: string): Invoice | undefined {
  const spare = fixtures.find((f) => f.file.includes("spare"));
  if (!spare) return undefined;
  if (books.invoices.has(idOf(spare.file))) return undefined;
  const invoice = received(books, spare, 0, user);
  send(books, invoice, 0);
  phase(invoice, "posting", "");
  const reference = invoice.detail.posting!.reference;
  later(700, () => {
    event(books, invoice, "demo", "worker lost", { signal: "SIGKILL" });
  });
  later(2000, () => {
    event(books, invoice, "demo", "worker back", {});
    phase(invoice, "reconciling", "");
    event(books, invoice, "demo", "searching the ERP", { reference });
  });
  later(3000, () => {
    confirm(books, invoice);
    event(books, invoice, "demo", "found once in the ERP", {
      entry: invoice.detail.posting!.erp_entry_id,
    });
  });
  return invoice;
}

function review(invoice: Invoice, given: S["ReviewBody"], user: string): string {
  const { detail } = invoice;
  if (detail.summary.phase !== "awaiting_review") return "this invoice is not waiting for a review";
  if (given.question !== detail.question) {
    return `this answer is for question ${given.question}, and the open question is ${detail.question}: read it again`;
  }
  const corrections = Object.fromEntries(
    Object.entries(given.corrections ?? {}).filter(([, v]) => v !== null),
  );
  detail.values = { ...detail.values, ...corrections } as S["Values-Output"];
  if (given.approve) detail.summary.approved_by = user;
  event(books, invoice, user, given.approve ? "approved" : "rejected", {
    kind: "review",
    question: given.question,
    asked_because: detail.summary.reason,
    review: { ...given, name: user } as S["AuditEntry"]["data"],
  });
  if (!given.approve) {
    const reason = `rejected by ${user}: ${given.reason}`;
    phase(invoice, "held", reason);
    event(books, invoice, "system", "finished", { state: "held", reason });
    return "";
  }
  send(books, invoice, 0, user);
  phase(invoice, "posting", "");
  later(1200, () => confirm(books, invoice));
  return "";
}

function resolve(invoice: Invoice, given: S["ResolveBody"], user: string): string | S["Resolved"] {
  const { detail } = invoice;
  if (detail.summary.phase !== "unresolved") return "this invoice is not waiting for the ledger";
  if (given.day >= new Date().toISOString().slice(0, 10)) {
    return `the ledger of ${given.day} is not closed yet`;
  }
  const row = detail.posting!;
  const found = given.entry_id ?? "ECR-000077";
  const done = posting(invoice, "confirmed", { erp_entry_id: found, attempt: row.attempt });
  books.ledger.set(done.reference, [entry(done.request, found)]);
  event(books, invoice, user, "unresolved -> confirmed", postingData(done));
  event(books, invoice, user, "ledger accepted", { kind: "ledger", state: "confirmed" });
  phase(invoice, "posted", "posted");
  event(books, invoice, "system", "finished", { state: "posted", reason: "posted" });
  return { state: "confirmed" };
}

function stream(request: IncomingMessage, response: ServerResponse, invoice: Invoice): void {
  response.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-store" });
  response.write(": open\n\n");
  let last = Number(request.headers["last-event-id"] ?? 0);
  const timer = setInterval(() => {
    for (const found of invoice.detail.events.filter((e) => e.id > last)) {
      last = found.id;
      response.write(`id: ${found.id}\nevent: audit\ndata: ${JSON.stringify(found)}\n\n`);
    }
  }, 200);
  request.on("close", () => clearInterval(timer));
}

async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
  const url = new URL(request.url ?? "/", "http://stub");
  const path = url.pathname;
  const method = request.method ?? "GET";

  if (path === "/__stub/reset" && method === "POST") {
    const chunks: Buffer[] = [];
    for await (const chunk of request) chunks.push(chunk as Buffer);
    const wanted = (JSON.parse(Buffer.concat(chunks).toString()) as { scenario: Scenario }).scenario;
    if (!SCENARIOS.includes(wanted)) return problem(response, 422, "no such scenario");
    reset(wanted);
    response.writeHead(204).end();
    return;
  }
  if (path === "/__stub/ready") {
    response.writeHead(204).end();
    return;
  }
  if (scenario === "gone") {
    request.socket.destroy();
    return;
  }
  if (scenario === "slow" && method === "GET") {
    await new Promise((done) => setTimeout(done, SLOW));
  }

  if (path === "/api/openapi.json") {
    const paths = scenario === "no-demo" ? {} : { "/api/demo/crash-during-posting": {} };
    return json(response, 200, { paths });
  }
  if (path === "/api/demo/walkthrough" && method === "GET") {
    if (scenario === "no-demo") return problem(response, 404, "Not Found");
    return json(response, 200, WALKTHROUGH, "WalkthroughView");
  }
  if (path === "/api/invoices" && method === "GET") {
    const view = url.searchParams.get("view") ?? "all";
    const wanted = view === "review" ? "awaiting_review" : view;
    const all = [...books.invoices.values()]
      .map((i) => i.detail.summary)
      .filter((s) => view === "all" || s.phase === wanted)
      .reverse();
    // Short pages, so that the interface is seen to follow the cursor.
    const from = Number(url.searchParams.get("cursor") ?? 0);
    const size = Math.min(Number(url.searchParams.get("limit") ?? 50), PAGE * 2);
    const next = from + size < all.length ? String(from + size) : null;
    const list = { items: all.slice(from, from + size), next_cursor: next };
    return json(response, 200, list, "InvoiceList");
  }
  if (path === "/api/settings" && method === "GET") {
    return json(response, 200, books.settings, "SettingsView");
  }
  if (path === "/api/ledger") {
    if (scenario === "erp-down") return problem(response, 502, "the ERP did not answer");
    const reference = url.searchParams.get("reference") ?? "";
    const entries = books.ledger.get(reference) ?? [];
    return json(response, 200, { reference, entries }, "Ledger");
  }

  const user = request.headers["x-user"];
  if (method !== "GET" && typeof user !== "string") return problem(response, 422, "x-user: Field required");
  const name = String(user);

  if (path === "/api/settings" && method === "PUT") {
    const change = await body<S["SettingsChange"]>(request, "SettingsChange");
    if (typeof change === "string") return problem(response, 422, change);
    if (scenario === "refused") return problem(response, 409, "the dial has no such stop");
    if (change.mode === "automatic" && !books.settings.valid) {
      return problem(response, 409, books.settings.stops[0]!.reason);
    }
    if (change.stop != null) {
      const stop = books.settings.stops.find((s) => Number(s.alpha) === Number(change.stop));
      if (!stop?.available) return problem(response, 409, stop?.reason ?? "the dial has no such stop");
      books.settings.stop = stop.alpha;
    }
    if (change.mode != null) books.settings.mode = change.mode;
    if (change.kill_switch != null) books.settings.kill_switch = change.kill_switch;
    return json(response, 200, books.settings, "SettingsView");
  }
  if (path === "/api/demo/crash-during-posting" && method === "POST") {
    const invoice = crash(name);
    if (!invoice) return problem(response, 409, "no fresh invoice is left: reset the demo");
    const crashing = { id: invoice.detail.summary.id, reference: invoice.detail.posting!.reference };
    return json(response, 200, crashing, "Crashing");
  }

  const match = /^\/api\/invoices\/([0-9a-f]{64})(?:\/(.*))?$/.exec(path);
  const invoice = match ? books.invoices.get(match[1]!) : undefined;
  if (!invoice) return problem(response, 404, "no such invoice");
  const rest = match![2] ?? "";

  if (rest === "") return json(response, 200, invoice.detail, "Detail");
  if (rest === "stream") return stream(request, response, invoice);
  const page = /^pages\/(\d+)\.png$/.exec(rest);
  if (page) {
    const number = invoice.fixture.file.slice(0, 2);
    const file = join(import.meta.dirname, `data/page-${number}-${page[1]}.png`);
    if (!existsSync(file)) return problem(response, 404, "this invoice has no such page");
    response.writeHead(200, { "content-type": "image/png" }).end(readFileSync(file));
    return;
  }
  if (rest === "review" && method === "POST") {
    const given = await body<S["ReviewBody"]>(request, "ReviewBody");
    if (typeof given === "string") return problem(response, 422, given);
    if (scenario === "refused") {
      return problem(response, 409, "this invoice is not waiting for a review");
    }
    if (scenario === "invalid") {
      return problem(response, 422, "corrections.total_gross: Input should be a valid decimal");
    }
    const refusal = review(invoice, given, name);
    if (refusal) return problem(response, 409, refusal);
    response.writeHead(204).end();
    return;
  }
  if (rest === "resolve" && method === "POST") {
    const given = await body<S["ResolveBody"]>(request, "ResolveBody");
    if (typeof given === "string") return problem(response, 422, given);
    const answer = resolve(invoice, given, name);
    if (typeof answer === "string") return problem(response, 409, answer);
    return json(response, 200, answer, "Resolved");
  }
  if (rest === "holder" && method === "PUT") {
    const given = await body<S["HolderBody"]>(request, "HolderBody");
    if (typeof given === "string") return problem(response, 422, given);
    const summary = invoice.detail.summary;
    if (summary.holder && summary.holder !== name) {
      return problem(response, 409, `${summary.holder} has this case`);
    }
    if (given.held !== Boolean(summary.holder)) {
      summary.holder = given.held ? name : null;
      event(books, invoice, name, given.held ? "taken" : "given back", {});
    }
    response.writeHead(204).end();
    return;
  }
  return problem(response, 404, "Not Found");
}

function checkTheBooks(): void {
  const found = [
    ...mismatches(dial(true, []), "SettingsView"),
    ...mismatches(WALKTHROUGH, "WalkthroughView"),
    ...mismatches(dial(false, ["x"]), "SettingsView"),
  ];
  for (const { detail } of newBooks().invoices.values()) {
    found.push(...mismatches(detail, "Detail"));
  }
  if (found.length) {
    throw new Error(`the stub does not match ui/openapi.json:\n${found.slice(0, 20).join("\n")}`);
  }
}

checkTheBooks();
const port = Number(process.argv[2] ?? process.env.STUB_PORT ?? 0);
const server = createServer((request, response) => {
  handle(request, response).catch((error: unknown) => {
    console.error(error);
    if (!response.headersSent) response.writeHead(500);
    response.end(JSON.stringify({ detail: "internal error" }));
  });
});
server.listen(port, "127.0.0.1", () => {
  const address = server.address();
  if (address && typeof address === "object") console.log(`stub on ${address.port}`);
});
