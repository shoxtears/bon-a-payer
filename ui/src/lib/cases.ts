/** What cannot go on by itself, and the one thing that may be done about each. */

import type { components } from "@/api/schema";
import { olderThanADay } from "./format";
import { headline } from "./text";

type Summary = components["schemas"]["Summary"];

export type Case = {
  summary: Summary;
  kind: string;
  cause: string;
  action: { label: string; href: string } | null;
  /** Said when nothing can be done here. */
  otherwise: string;
};

function caseOf(summary: Summary): Case | null {
  const { id, phase, reason } = summary;
  const found = (kind: string, action: Case["action"], otherwise = ""): Case => ({
    summary,
    kind,
    cause: headline(reason),
    action,
    otherwise,
  });
  const review = (label: string) => ({ label, href: `/invoices/${id}` });
  switch (phase) {
    case "unresolved":
      return found("Unresolved posting", {
        label: "Look up the ledger",
        href: `/reconciliation/${id}`,
      });
    case "discrepant":
      return found("Discrepant entry", null, "Settle it in the ERP. This invoice is closed here.");
    case "gone":
      return found("Stopped", null, "Send the file again to start over.");
    case "awaiting_review":
      if (summary.posting_state === "rejected") {
        return found("Refused posting", review("Decide again"));
      }
      return olderThanADay(summary.since) ? found("Waiting over a day", review("Decide")) : null;
    default:
      return null;
  }
}

/** Oldest first. */
export function cases(invoices: Summary[]): Case[] {
  return invoices
    .map(caseOf)
    .filter((c) => c !== null)
    .toSorted((a, b) => a.summary.since.localeCompare(b.summary.since));
}
