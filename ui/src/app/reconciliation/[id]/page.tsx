import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Failure } from "@/components/failure";
import { Live } from "@/components/live";
import { ResolveForm } from "@/components/resolve-form";
import { Timeline } from "@/components/timeline";
import { call, isId, type Result, type S } from "@/lib/api";
import { date, money, time } from "@/lib/format";
import { myName } from "@/lib/name";
import { IN_FLIGHT, phaseDetail, phaseName } from "@/lib/text";

export const metadata: Metadata = { title: "Posting" };

function Ledger({ ledger }: { ledger: Result<S["Ledger"]> | null }) {
  if (!ledger) return <p className="note">Nothing has been prepared for posting.</p>;
  if (!ledger.ok) {
    return (
      <p className="error" role="alert">
        The ledger cannot be read: {ledger.detail}
      </p>
    );
  }
  const { entries } = ledger.data;
  return (
    <>
      <p className="count-line" data-testid="ledger-count">
        {entries.length === 0
          ? "No entry under this reference."
          : entries.length === 1
            ? "1 entry under this reference."
            : `${entries.length} entries under this reference.`}
      </p>
      <ul className="entries">
        {entries.map((entry) => (
          <li key={entry.entry_id}>
            <code>{entry.entry_id}</code>
            <span>{date(entry.day)}</span>
            <span>{entry.invoice_number}</span>
            <span className="figure">
              {money(entry.total_gross.amount, entry.total_gross.currency)}
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

export default async function Posting({ params }: PageProps<"/reconciliation/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  const [found, name] = await Promise.all([call<S["Detail"]>(`/api/invoices/${id}`), myName()]);
  if (!found.ok && found.status === 404) notFound();
  if (!found.ok) return <Failure {...found} />;
  const { summary, posting, events, attempt } = found.data;
  const reference = posting?.reference ?? summary.reference;
  const ledger = reference
    ? await call<S["Ledger"]>(`/api/ledger?${new URLSearchParams({ reference })}`)
    : null;
  const busy = IN_FLIGHT.includes(summary.phase);

  return (
    <>
      <div className="title">
        <h1>{summary.supplier ?? summary.file_name}</h1>
        <dl className="facts">
          <div>
            <dt>Invoice</dt>
            <dd>
              <Link href={`/invoices/${id}`}>{summary.number ?? "not read"}</Link>
            </dd>
          </div>
          <div>
            <dt>Total incl. VAT</dt>
            <dd className="strong">{money(summary.total, summary.currency)}</dd>
          </div>
        </dl>
      </div>
      <Live id={id} after={events.at(-1)?.id ?? 0} busy={busy} />

      {summary.phase === "unresolved" && (
        <section className="unresolved" aria-labelledby="unknown">
          <h2 id="unknown">What is not known</h2>
          <p>
            It is not known whether the ERP booked this invoice under <code>{reference}</code>: look
            up that reference in the ledger of the accounting day once it is closed, and give the day
            here.
          </p>
          <ResolveForm id={id} attempt={attempt} name={name} />
        </section>
      )}

      <div className="reconciliation">
        <div className="books">
          <section aria-labelledby="state">
            <h2 id="state">Posting</h2>
            <p className={`phase phase-${summary.phase}`}>
              <strong data-testid="phase">{phaseName(summary.phase, summary.reason)}</strong>
            </p>
            {posting ? (
              <dl className="pairs">
                {posting.label.toLowerCase() !== phaseName(summary.phase, summary.reason).toLowerCase() && (
                  <div>
                    <dt>State</dt>
                    <dd>{posting.label}</dd>
                  </div>
                )}
                <div>
                  <dt>Reference</dt>
                  <dd>
                    <code>{posting.reference}</code>
                  </dd>
                </div>
                <div>
                  <dt>Attempt</dt>
                  <dd>{posting.attempt}</dd>
                </div>
                <div>
                  <dt>ERP entry</dt>
                  <dd>{posting.erp_entry_id ?? "none reported"}</dd>
                </div>
                <div>
                  <dt>Since</dt>
                  <dd>{time(posting.updated_at, true)}</dd>
                </div>
                {posting.detail && (
                  <div>
                    <dt>Detail</dt>
                    <dd>{posting.detail}</dd>
                  </div>
                )}
              </dl>
            ) : (
              <p className="note">
                {summary.reason ? phaseDetail(summary.phase, summary.reason) : "No posting yet."}
              </p>
            )}
          </section>
          <section aria-labelledby="ledger">
            <h2 id="ledger">The ERP&apos;s ledger</h2>
            <Ledger ledger={ledger} />
          </section>
        </div>
        <section aria-labelledby="trail">
          <h2 id="trail">Audit trail</h2>
          <Timeline events={events} />
        </section>
      </div>
    </>
  );
}
