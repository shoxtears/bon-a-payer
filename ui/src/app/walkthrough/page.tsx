import type { Metadata } from "next";
import { Failure } from "@/components/failure";
import { call, type S } from "@/lib/api";
import { money } from "@/lib/format";

export const metadata: Metadata = { title: "Lost answer" };

function Program({ column }: { column: S["WalkColumn"] }) {
  return (
    <section>
      <h2>{column.name}</h2>
      <ol className="timeline" aria-label="Calls in order">
        {column.steps.map((step) => (
          <li key={`${step.at} ${step.text}`} className={step.by_erp ? "by-erp" : undefined}>
            <span className="at">{step.at.toFixed(1)} s</span>
            <div>
              <p>{step.text}</p>
              {step.times > 1 && (
                <p className="said">
                  {step.times} times, until {step.until?.toFixed(1)} s
                </p>
              )}
            </div>
          </li>
        ))}
      </ol>
      <div>
        <h3>Ledger at the end of the day</h3>
        <ul className="entries" aria-label="Ledger">
          {column.ledger.map((entry) => (
            <li key={entry.number}>
              <span>
                <code>{entry.number}</code> {entry.invoice}
              </span>
              <span className="figure">{money(entry.total, entry.currency)}</span>
            </li>
          ))}
        </ul>
      </div>
      <p className={`verdict ending-${column.ending}`}>{column.verdict}</p>
      <p className="note">{column.matrix}</p>
    </section>
  );
}

export default async function Walkthrough() {
  const found = await call<S["WalkthroughView"]>("/api/demo/walkthrough");
  if (!found.ok) return <Failure {...found} />;
  const shown = found.data;

  return (
    <div className="walkthrough">
      <h1>One lost answer, three programs</h1>
      <p className="headline">{shown.intro}</p>
      <div className="walk">
        {shown.columns.map((column) => (
          <Program key={column.name} column={column} />
        ))}
      </div>
      <h2>When is looking first enough?</h2>
      <p>{shown.search}</p>
      <h2>What it costs ours</h2>
      <p>{shown.ours}</p>
      <p className="note">
        {shown.recorded} {shown.counted}
      </p>
    </div>
  );
}
