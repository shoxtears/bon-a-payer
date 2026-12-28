/** The words for what the API reports. */

import type { components } from "@/api/schema";
import { label } from "./evidence";
import { date, decimal } from "./format";

type S = components["schemas"];

export const CHECK_NAMES: Record<S["CheckName"], string> = {
  document_type: "Kind of document",
  order_link: "Order",
  receipt: "Goods received",
  quantity: "Quantity",
  price: "Price",
  tax: "VAT and totals",
  bank_account: "Bank account",
  xml_matches_page: "XML matches the page",
  binding: "Field placement",
  identity: "Supplier and buyer",
  no_duplicate: "Not a duplicate",
};

export const CHECK_STATUS: Record<S["CheckStatus"], string> = {
  failed: "Failed",
  missing: "Not decided",
  confirmed: "Confirmed",
  not_applicable: "Does not apply",
};

export const PHASES: Record<S["Phase"], string> = {
  reading: "Being read",
  awaiting_review: "Waits for a person",
  posting: "Being posted",
  reconciling: "Searching the ERP",
  unresolved: "Unresolved",
  posted: "Posted",
  held: "Held",
  discrepant: "Discrepant",
  gone: "Stopped",
};

const NOT_STARTED = "received, not started yet";

/** A file that nothing has begun on is not "being read". */
export function phaseName(phase: S["Phase"], reason: string): string {
  return phase === "reading" && reason === NOT_STARTED ? "Received, not started yet" : PHASES[phase];
}

/** What follows the state of an invoice. */
export function phaseDetail(phase: S["Phase"], reason: string): string {
  if (phase === "gone") {
    return "Processing of this file ended before it was finished. Send the file again to start over.";
  }
  if (phase === "reading" && reason === NOT_STARTED) {
    return "Nothing has begun on this file. The system starts it by itself.";
  }
  return headline(reason);
}

export const IN_FLIGHT: readonly S["Phase"][] = ["reading", "posting", "reconciling"];

const ACTIONS: Record<string, string> = {
  uploaded: "File received",
  received: "Workflow started",
  decided: "Checked",
  asked: "Asked a person",
  approved: "Approved",
  rejected: "Rejected",
  taken: "Case taken",
  "given back": "Case given back",
  "posting created": "Posting prepared",
  "posting taken over": "Posting taken over",
  "ready -> dispatched": "Marked as sent to the ERP",
  "dispatched -> confirmed": "Found in the ERP",
  "dispatched -> rejected": "Refused by the ERP",
  "dispatched -> unresolved": "Outcome unknown",
  "dispatched -> discrepant": "The ERP holds something else",
  "unresolved -> confirmed": "Confirmed on the ledger",
  "unresolved -> ready": "Released by the ledger",
  "unresolved -> discrepant": "The ledger holds something else",
  "ready -> void": "Posting withdrawn, not sent",
  "changed before posting": "Checks changed before posting",
  "posting refused": "Posting refused before sending",
  "ledger refused": "Ledger answer refused",
  "ledger accepted": "Ledger answer accepted",
  "worker lost": "Worker killed",
  "worker back": "Worker restarted",
  "searching the ERP": "Searching the ERP",
  "found once in the ERP": "Found once in the ERP",
  finished: "Finished",
  "started by the sweeper": "Started by the periodic check",
  "ended before it started": "Ended before it started",
};

export const actionName = (action: string): string => ACTIONS[action] ?? action;

const VERIFIER: Record<string, string> = {
  wrong_field: "the value read seems to belong to another field",
  conflict: "the values read disagree",
  not_found: "the value was not found on the page",
};

/** A number as the checks write one, and an amount in euros. */
const N = String.raw`(-?\d+(?:\.\d+)?)`;
const EUR = `${N} EUR`;

const euros = (amount: string): string =>
  new Intl.NumberFormat("fr-FR", {
    style: "currency",
    currency: "EUR",
    maximumFractionDigits: 4,
  }).format(amount as Intl.StringNumericLiteral);

const share = (rate: string): string => `${decimal(rate)} %`;

/**
 * One side of a comparison, as a French figure where the name says that it is one. Numbers of
 * invoices, orders and accounts may be all digits too and stay as written.
 */
function value(what: string, written: string): string {
  if (!new RegExp(`^${N}$`).test(written)) return written;
  if (/^Total |(net amount|unit price)$/.test(what)) return euros(written);
  return / quantity$/.test(what) ? decimal(written) : written;
}

/** Text from the document as the check writes it, in Python's quotes. */
const QUOTED = String.raw`(?:'(.*)'|"(.*)")`;

/** The text between the quotes: one of the two patterns of ``QUOTED`` found nothing. */
const unquoted = (single: string | undefined, double: string | undefined): string =>
  (single ?? double ?? "").replace(/\\(['\\])/g, "$1");

/**
 * The sentences of ``src/bap/match``, said again for an accountant. Each pattern takes a whole
 * sentence. Text from the document only ever stands where ``(.+)`` is, and is given back as it
 * is. A sentence that fits none stays as the API wrote it.
 */
const SENTENCES: [RegExp, (...found: string[]) => string][] = (
  [
    [
      `(.+): billed now ${N} plus earlier ${N}, limit ${N}`,
      (what, now, before, limit) =>
        `${what}: ${decimal(now)} billed now and ${decimal(before)} before, the deliveries allow ${decimal(limit)}`,
    ],
    [
      "(.+): no accepted quantity on the billed orders",
      (what) => `${what}: no delivery is recorded`,
    ],
    [
      `(.+): VAT rate ${N}%, catalogue ${N}%`,
      (what, billed, listed) =>
        `${what}: VAT charged at ${share(billed)}, the catalogue says ${share(listed)}`,
    ],
    [
      `(.+): billed ${EUR}, agreed ${EUR}, limit ${EUR}`,
      (what, billed, agreed) => `${what}: billed at ${euros(billed)}, agreed at ${euros(agreed)}`,
    ],
    [
      `(.+): billed ${EUR}, the billed orders agreed ${EUR} for it, limit ${EUR}`,
      (what, billed, agreed) =>
        `${what}: ${euros(billed)} billed, ${euros(agreed)} agreed on the orders`,
    ],
    [
      `(?:Total excess over agreed prices|Amounts above what the billed orders agreed add up to) ${EUR}, limit ${EUR}`,
      (above, limit) =>
        `Billed ${euros(above)} above the agreed prices, at most ${euros(limit)} is let through`,
    ],
    [
      `Extra charges ${EUR}, limit ${EUR}`,
      (charged, limit) =>
        `Extra charges of ${euros(charged)}, at most ${euros(limit)} is let through`,
    ],
    [
      `(.+): stated ${EUR}, computed ${EUR}`,
      (what, stated, computed) =>
        `${what}: the invoice says ${euros(stated)}, the calculation gives ${euros(computed)}`,
    ],
    [
      "(.+): page shows (.+), XML shows (.+)",
      (what, page, xml) =>
        `${what}: the page says ${value(what, page)}, the data inside the file says ${value(what, xml)}`,
    ],
    [
      `Same total and articles as invoice (.+) of ${EUR}, and the receipts do not cover both`,
      (number, total) =>
        `Same amount and articles as invoice ${number} (${euros(total)}), and not enough was delivered for both`,
    ],
    [
      "Invoice number (.+) is already registered as (.+)",
      (_, earlier) => `Invoice ${earlier} is already in the books`,
    ],
    [
      String.raw`Account (\S+) is not usable on (\d{4}-\d{2}-\d{2}) \(.*\)`,
      (account, day) => `Account ${account} may not be used on ${date(day)}`,
    ],
    [
      "([a-z_]+(?:\\.[a-z_0-9]+)*): the verifier reports (wrong_field|conflict|not_found)",
      (path, status) => `${label(path)}: ${VERIFIER[status]}`,
    ],
    [
      "The XML states no document type code",
      () => "The invoice data do not say what kind of document this is",
    ],
    [
      String.raw`The XML has document type code (.+), and an invoice has 380`,
      (code) => `The invoice data mark it as document type ${code}, an ordinary invoice is 380`,
    ],
    [
      `The XML refers to an earlier invoice ${QUOTED}`,
      (single, double) => {
        const number = unquoted(single, double);
        return number
          ? `The invoice data refer to an earlier invoice ${number}`
          : "The invoice data refer to an earlier invoice without giving its number";
      },
    ],
    [
      "No title of an invoice was found on the page",
      () => "No title “Facture” or “Invoice” was found on the page",
    ],
    [
      `The page is headed ${QUOTED}, which is no ordinary invoice`,
      (single, double) =>
        `The page is headed “${unquoted(single, double)}”: this is no ordinary invoice`,
    ],
    [
      `The page shows ${QUOTED} as or beside its title`,
      (single, double) =>
        `“${unquoted(single, double)}” stands at or beside the title: please look what kind of document it is`,
    ],
    [
      `An extra charge labelled ${QUOTED} names no service that comes with delivery`,
      (single, double) =>
        `The extra charge “${unquoted(single, double)}” is not clearly a delivery service`,
    ],
    [
      "An extra charge without a label names no service that comes with delivery",
      () => "An extra charge has no label, so it is not clearly a delivery service",
    ],
  ] satisfies [string, (...found: string[]) => string][]
).map(([pattern, say]) => [new RegExp(`^${pattern}$`), say]);

function plain(sentence: string): string {
  for (const [pattern, say] of SENTENCES) {
    const found = pattern.exec(sentence);
    if (found) return say(...found.slice(1));
  }
  return sentence;
}

/** The API's reason as one sentence for each finding, in plain words. */
export function findings(reason: string): string[] {
  // Not inside brackets: a refused bank account lists its periods there.
  return reason.split(/; (?![^()]*\))/).map((part) => {
    const said = plain(part);
    return said.charAt(0).toUpperCase() + said.slice(1);
  });
}

/** For a list, where one finding has to do: the first, and how many follow. */
export function headline(reason: string): string {
  const [first = "", ...rest] = findings(reason);
  return rest.length ? `${first} (and ${rest.length} more)` : first;
}
