import type { Metadata } from "next";
import Link from "next/link";
import { Failure } from "@/components/failure";
import { QueueList } from "@/components/queue-list";
import { Summary } from "@/components/summary";
import { allInvoices, isDemo, type S } from "@/lib/api";
import { age, money } from "@/lib/format";
import { overview } from "@/lib/overview";
import { headline } from "@/lib/text";

export const metadata: Metadata = { title: "Queue" };

const TABS = [
  { view: "review", label: "Needs you", phase: "awaiting_review", empty: "No invoice waits for you." },
  { view: "unresolved", label: "Unresolved", phase: "unresolved", empty: "No posting is unresolved." },
  { view: "posted", label: "Posted", phase: "posted", empty: "No invoice is posted yet." },
  { view: "held", label: "Held", phase: "held", empty: "No invoice is held." },
] as const;

export default async function Queue({ searchParams }: PageProps<"/">) {
  const { view } = await searchParams;
  const tab = TABS.find((t) => t.view === view) ?? TABS[0];
  const [found, demo] = await Promise.all([allInvoices(), isDemo()]);
  if (!found.ok) return <Failure {...found} />;

  const of = (phase: S["Phase"]) => found.data.filter((i) => i.phase === phase);
  // Work to do is oldest first; what is done is newest first.
  const waiting = tab.view === "review" || tab.view === "unresolved";
  const rows = of(tab.phase)
    .toSorted((a, b) => (waiting ? 1 : -1) * a.since.localeCompare(b.since))
    .map((i) => ({
      id: i.id,
      href: tab.view === "unresolved" ? `/reconciliation/${i.id}` : `/invoices/${i.id}`,
      supplier: i.supplier ?? i.file_name,
      number: i.number ?? "not read",
      total: money(i.total, i.currency),
      reason: tab.view === "posted" ? (i.reference ?? i.reason) : headline(i.reason),
      age: age(i.since),
      holder: i.holder,
    }));

  return (
    <>
      <h1 className="visually-hidden">Queue</h1>
      {view === undefined && found.data.length > 0 && (
        <Summary found={overview(found.data)} demo={demo} />
      )}
      <nav className="tabs" aria-label="Queue">
        {TABS.map((t) => (
          <Link
            key={t.view}
            href={t.view === "review" ? "/" : `/?view=${t.view}`}
            aria-current={t === tab ? "page" : undefined}
          >
            {t.label} <span className="count">{of(t.phase).length}</span>
          </Link>
        ))}
      </nav>
      {rows.length === 0 ? (
        <p className="empty">{tab.empty}</p>
      ) : (
        <QueueList rows={rows} last={tab.view === "posted" ? "Posted under" : "Why"} />
      )}
    </>
  );
}
