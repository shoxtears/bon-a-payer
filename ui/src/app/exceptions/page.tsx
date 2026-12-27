import type { Metadata } from "next";
import Link from "next/link";
import { Failure } from "@/components/failure";
import { Holder, NameForm } from "@/components/holder";
import { allInvoices } from "@/lib/api";
import { cases } from "@/lib/cases";
import { age, money, totals } from "@/lib/format";
import { myName } from "@/lib/name";

export const metadata: Metadata = { title: "Exceptions" };

export default async function Exceptions() {
  const [found, name] = await Promise.all([allInvoices(), myName()]);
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
        <p className="empty">Nothing is stuck. New cases appear here, oldest first.</p>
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
