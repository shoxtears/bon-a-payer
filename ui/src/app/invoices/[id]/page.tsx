import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Decision } from "@/components/decision";
import { Failure } from "@/components/failure";
import { InvoiceView } from "@/components/invoice-view";
import { Live } from "@/components/live";
import { allInvoices, call, isId, type S } from "@/lib/api";
import { date, money, time } from "@/lib/format";
import { myName } from "@/lib/name";
import { IN_FLIGHT, phaseDetail, phaseName } from "@/lib/text";

export const metadata: Metadata = { title: "Invoice" };

export default async function Invoice({ params }: PageProps<"/invoices/[id]">) {
  const { id } = await params;
  if (!isId(id)) notFound();
  const [found, list, name] = await Promise.all([
    call<S["Detail"]>(`/api/invoices/${id}`),
    allInvoices(),
    myName(),
  ]);
  if (!found.ok && found.status === 404) notFound();
  if (!found.ok) return <Failure {...found} />;
  const detail = found.data;
  const { summary, posting } = detail;

  const next = (list.ok ? list.data : [])
    .filter((i) => i.phase === "awaiting_review" && i.id !== id)
    .toSorted((a, b) => a.since.localeCompare(b.since))[0];
  const last = detail.events.at(-1)?.id ?? 0;

  return (
    <>
      <div className="title">
        <h1>{summary.supplier ?? summary.file_name}</h1>
        <dl className="facts">
          <div>
            <dt>Invoice</dt>
            <dd>{summary.number ?? "not read"}</dd>
          </div>
          <div>
            <dt>Total incl. VAT</dt>
            <dd className="strong">{money(summary.total, summary.currency)}</dd>
          </div>
          <div>
            <dt>Issued</dt>
            <dd>{date(detail.values?.issue_date)}</dd>
          </div>
          <div>
            <dt>Received</dt>
            <dd>{date(summary.received_on)}</dd>
          </div>
        </dl>
      </div>
      <p className={`phase phase-${summary.phase}`}>
        <strong>{phaseName(summary.phase, summary.reason)}.</strong>{" "}
        {summary.phase === "posted"
          ? `ERP entry ${posting?.erp_entry_id ?? "not reported"}, ${time(summary.since)}.`
          : phaseDetail(summary.phase, summary.reason)}
        {(posting || IN_FLIGHT.includes(summary.phase)) && (
          <Link href={`/reconciliation/${id}`}>Follow the posting</Link>
        )}
        {next && <Link href={`/invoices/${next.id}`}>Next waiting invoice</Link>}
      </p>
      {IN_FLIGHT.includes(summary.phase) && <Live id={id} after={last} busy />}
      <InvoiceView key={id} detail={detail}>
        <Decision key={id} detail={detail} name={name} />
      </InvoiceView>
    </>
  );
}
