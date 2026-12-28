/** What the system did with what it received, counted from the list, in everyday words. */

import type { components } from "@/api/schema";

type S = components["schemas"];

const WHY: Record<S["CheckName"], string> = {
  document_type: "it may not be an ordinary invoice",
  order_link: "the purchase order is not clear",
  receipt: "the goods were not received",
  quantity: "more is billed than arrived",
  price: "the price is higher than ordered",
  tax: "the VAT or a total is wrong",
  bank_account: "the bank account is not the one on file",
  xml_matches_page: "the two versions inside the file differ",
  binding: "a value could not be placed with certainty",
  identity: "the supplier or the buyer does not match",
  no_duplicate: "it looks like a repeat",
};

function why({ held_by, posting_state, reason }: S["Summary"]): string {
  if (held_by) return WHY[held_by];
  if (posting_state === "rejected") return "the accounting system refused it";
  if (reason === "assisted mode") return "every invoice is checked by a person just now";
  if (reason === "the kill switch is on") return "posting is switched off";
  if (reason.startsWith("no threshold is certified")) {
    return "approval without a person is not certified for this version";
  }
  return "another reason";
}

export type Overview = {
  received: number;
  alone: number;
  afterAPerson: number;
  waiting: number;
  /** Most frequent first. */
  reasons: { why: string; count: number }[];
  unresolved: number;
  held: number;
  wrong: number;
  stopped: number;
  unfinished: number;
};

export function overview(invoices: S["Summary"][]): Overview {
  const of = (...phases: S["Phase"][]) => invoices.filter((i) => phases.includes(i.phase));
  const posted = of("posted");
  const waiting = of("awaiting_review");
  const reasons = new Map<string, number>();
  for (const invoice of waiting) reasons.set(why(invoice), (reasons.get(why(invoice)) ?? 0) + 1);
  return {
    received: invoices.length,
    alone: posted.filter((i) => i.approved_by === null).length,
    afterAPerson: posted.filter((i) => i.approved_by !== null).length,
    waiting: waiting.length,
    reasons: [...reasons]
      .map(([why, count]) => ({ why, count }))
      .toSorted((a, b) => b.count - a.count || a.why.localeCompare(b.why)),
    unresolved: of("unresolved").length,
    held: of("held").length,
    wrong: of("discrepant").length,
    stopped: of("gone").length,
    unfinished: of("reading", "posting", "reconciling").length,
  };
}
