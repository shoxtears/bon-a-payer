import Link from "next/link";
import type { Overview } from "@/lib/overview";

const invoices = (count: number) => (count === 1 ? "invoice" : "invoices");

/** The first thing on the first screen, for a reader who has never seen an accounting system. */
export function Summary({ found, demo }: { found: Overview; demo: boolean }) {
  const rest: [number, string, string][] = [
    [found.afterAPerson, "posted after a person approved", "/?view=posted"],
    [found.unfinished, "still being processed", "/reconciliation"],
    [found.unresolved, "unresolved: it is not yet known whether it was posted", "/?view=unresolved"],
    [found.held, "held back and not posted", "/?view=held"],
    [found.wrong, "not as sent in the accounting system", "/exceptions"],
    [found.stopped, "stopped before the end", "/exceptions"],
  ];
  return (
    <section className="overview" aria-label="What the system did">
      <p className="headline">
        {found.received} supplier {invoices(found.received)} received.{" "}
        <strong>{found.alone} approved without a person</strong> and posted to the accounting system.{" "}
        <strong>
          {found.waiting} {found.waiting === 1 ? "waits" : "wait"} for a person
        </strong>
        {found.reasons.length > 0 ? ", because:" : "."}
      </p>
      {found.reasons.length > 0 && (
        <ul className="why">
          {found.reasons.map(({ why, count }) => (
            <li key={why}>
              <span className="figure">{count}</span> {why}
            </li>
          ))}
        </ul>
      )}
      {rest.some(([count]) => count > 0) && (
        <p className="rest">
          Also:{" "}
          {rest
            .filter(([count]) => count > 0)
            .map(([count, what, href]) => (
              <Link key={what} href={href}>
                {count} {what}
              </Link>
            ))}
        </p>
      )}
      {demo && <p className="note">Demo data: the companies and the invoices are generated.</p>}
    </section>
  );
}
