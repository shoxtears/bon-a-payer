import type { Metadata } from "next";
import Link from "next/link";
import { Failure } from "@/components/failure";
import { Holder, NameForm } from "@/components/holder";
import { allInvoices, isDemo } from "@/lib/api";
import { cases } from "@/lib/cases";
import { age, money, totals } from "@/lib/format";
import { myName } from "@/lib/name";

export const metadata: Metadata = { title: "Exceptions" };

function Nothing({ demo }: { demo: boolean }) {
  return (
    <div className="empty">
      <p>Nothing is stuck. A case appears here when:</p>
      <ul>
        <li>it is not known whether the ERP booked an invoice;</li>
        <li>the ERP holds something else than what was sent;</li>
        <li>the ERP refused an invoice;</li>
        <li>the processing of a file stopped before the end;</li>
        <li>an invoice has waited for a person for more than a day.</li>
      </ul>
      {demo && (
        <p>
          The demo&rsquo;s fault button, <q>Kill the worker during a posting</q> on{" "}
          <Link href="/reconciliation">Reconciliation</Link>, leaves no case here: the system finds
          the booking in the ERP by itself. A waiting invoice appears here after a day.
        </p>
      )}
    </div>
  );
}

export default async function Exceptions() {
  const [found, name, demo] = await Promise.all([allInvoices(), myName(), isDemo()]);
  if (!found.ok) return <Failure {...found} />;
  const open = cases(found.data);
  const unread = open.filter((c) => c.summary.total === null).length;

  return (
    <>
      <h1>Exceptions</h1>
      <dl className="facts summary">
        <div>
          <dt>Open cases</dt>
          <dd className="strong">{open.length}</dd>
        </div>
        <div>
          <dt>Amount</dt>
          <dd className="strong">
            {totals(open.map((c) => c.summary)).join(" and ") || "none"}
            {unread > 0 && ` (${unread} without a total)`}
          </dd>
        </div>
        <div>
          <dt>Oldest</dt>
          <dd className="strong">{open[0] ? age(open[0].summary.since) : "none"}</dd>
        </div>
      </dl>
      <NameForm name={name} />
      {open.length === 0 ? (
        <Nothing demo={demo} />
      ) : (
        <ul className="cases" aria-label="Open cases, oldest first">
          {open.map(({ summary, kind, cause, action, otherwise }) => (
            <li key={summary.id}>
              <span className="figure age">{age(summary.since)}</span>
              <div className="cause">
                <p>
                  <strong>{kind}</strong> {summary.supplier ?? summary.file_name}
                </p>
                <p>{cause}</p>
              </div>
              <span className="figure amount">{money(summary.total, summary.currency)}</span>
              <Holder id={summary.id} holder={summary.holder} name={name} />
              <div className="action">
                {action ? (
                  <Link
                    href={action.href}
                    className="button"
                    prefetch={false}
                    aria-label={`${action.label}: ${summary.supplier ?? summary.file_name}`}
                  >
                    {action.label}
                  </Link>
                ) : (
                  <span className="note">{otherwise}</span>
                )}
              </div>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}
