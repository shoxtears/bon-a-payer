import type { Metadata } from "next";
import Link from "next/link";
import { CrashButton } from "@/components/crash-button";
import { Failure } from "@/components/failure";
import { allInvoices, isDemo, type S } from "@/lib/api";
import { age, money } from "@/lib/format";
import { myName } from "@/lib/name";
import { phaseName } from "@/lib/text";

export const metadata: Metadata = { title: "Reconciliation" };

const OPEN: S["Phase"][] = ["unresolved", "reconciling", "posting", "reading"];
const RECENT = 10;

export default async function Reconciliation() {
  const [found, demo, name] = await Promise.all([allInvoices(), isDemo(), myName()]);
  if (!found.ok) return <Failure {...found} />;
  const open = found.data.filter((i) => OPEN.includes(i.phase));
  const done = found.data
    .filter((i) => i.phase === "posted" || i.phase === "discrepant")
    .toSorted((a, b) => b.since.localeCompare(a.since))
    .slice(0, RECENT);

  const list = (items: S["Summary"][]) => (
    <ul className="postings">
      {items.map((i) => (
        <li key={i.id}>
          <Link href={`/reconciliation/${i.id}`} prefetch={false}>
            <span className={`phase-word phase-${i.phase}`}>{phaseName(i.phase, i.reason)}</span>
            <span>{i.supplier ?? i.file_name}</span>
            <span className="figure">{money(i.total, i.currency)}</span>
            <code>{i.reference ?? ""}</code>
            <span className="figure">{age(i.since)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );

  return (
    <div className="narrow">
      <h1>Reconciliation</h1>
      {demo && <CrashButton name={name} />}
      <h2>Not finished</h2>
      {open.length ? list(open) : <p className="empty">No posting is under way.</p>}
      <h2>Last finished</h2>
      {done.length ? list(done) : <p className="empty">Nothing is posted yet.</p>}
    </div>
  );
}
