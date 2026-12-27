/** The words for what the API reports. */

import type { components } from "@/api/schema";
import { label } from "./evidence";

type S = components["schemas"];

export const CHECK_NAMES: Record<S["CheckName"], string> = {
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
  wrong_field: "the verifier finds this value under another field",
  conflict: "the verifier finds values that disagree",
  not_found: "the verifier did not find this value",
};

/** The API's reason as one sentence for each finding, with field paths put into words. */
export function findings(reason: string): string[] {
  return reason.split("; ").map((part) => {
    const said = part.replace(
      /^([a-z_]+(?:\.[a-z_0-9]+)*): the verifier reports (wrong_field|conflict|not_found)$/,
      (_, path: string, status: string) => `${label(path)}: ${VERIFIER[status]}`,
    );
    return said.charAt(0).toUpperCase() + said.slice(1);
  });
}

/** For a list, where one finding has to do: the first, and how many follow. */
export function headline(reason: string): string {
  const [first = "", ...rest] = findings(reason);
  return rest.length ? `${first} (and ${rest.length} more)` : first;
}
