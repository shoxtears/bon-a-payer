"use client";

import { useState, type ReactNode } from "react";
import type { components } from "@/api/schema";
import { evidenceOf } from "@/lib/evidence";
import { date, decimal, money } from "@/lib/format";
import { CHECK_NAMES, CHECK_STATUS, headline } from "@/lib/text";
import { DocumentPane } from "./document-pane";
import { Reason } from "./reason";

type S = components["schemas"];

function notApplying(checks: S["Check"][]): string {
  const count = checks.filter((c) => c.status === "not_applicable").length;
  return `, ${count} ${count === 1 ? "does" : "do"} not apply`;
}

const ORDER = { failed: 0, missing: 1, confirmed: 2, not_applicable: 3 } as const;

export function InvoiceView({ detail, children }: { detail: S["Detail"]; children: ReactNode }) {
  const checks = detail.checks.toSorted((a, b) => ORDER[a.status] - ORDER[b.status]);
  const open = checks.filter((c) => c.status === "failed" || c.status === "missing");
  const rest = checks.filter((c) => !open.includes(c));
  // Opens on what holds the invoice, with its evidence drawn.
  const [selected, select] = useState(
    open[0] ? `check:${open[0].name}` : "value:total_gross",
  );
  const seen = evidenceOf(detail, selected);
  const inXml = detail.pages.length ? seen.filter((e) => e.xpath) : [];
  const doc = detail.page ?? detail.xml;
  const values = detail.values;

  const row = (key: string, className: string, content: ReactNode) => (
    <li key={key} className={className}>
      <button type="button" aria-pressed={selected === key} onClick={() => select(key)}>
        {content}
      </button>
      {selected === key && inXml.length > 0 && (
        <ul className="in-xml">
          {inXml.slice(0, 3).map((e, i) => (
            <li key={i}>
              In the XML: {e.text} <code>{e.xpath}</code>
            </li>
          ))}
        </ul>
      )}
    </li>
  );

  const check = (c: S["Check"]) =>
    row(
      `check:${c.name}`,
      `check check-${c.status}`,
      <>
        <span className="status">{CHECK_STATUS[c.status]}</span>
        <span className="name">{CHECK_NAMES[c.name]}</span>
        <span className="sentence">{headline(c.reason)}</span>
      </>,
    );
  const chosen = checks.find((c) => `check:${c.name}` === selected);

  const amounts: [string, string, string][] = [
    ["supplier_id", "Supplier account", values?.supplier_id ?? "not found"],
    ["number", "Invoice number", values?.number ?? "not read"],
    ["issue_date", "Issue date", date(values?.issue_date)],
    ["currency", "Currency", values?.currency ?? "not read"],
    ["total_net", "Total before VAT", money(values?.total_net, values?.currency)],
    ["total_vat", "VAT", money(values?.total_vat, values?.currency)],
    ["total_gross", "Total incl. VAT", money(values?.total_gross, values?.currency)],
  ];

  return (
    <div className="invoice">
      <DocumentPane detail={detail} seen={seen} />
      <div className="findings">
        <section aria-labelledby="checks">
          <h2 id="checks">Checks</h2>
          {detail.checks.length === 0 && <p className="note">No check has run yet.</p>}
          {open.length > 0 && <ul className="checks">{open.map(check)}</ul>}
          {chosen && chosen.reason.includes("; ") && (
            <div className="detail-reason">
              <Reason key={chosen.name} text={chosen.reason} />
            </div>
          )}
          {rest.length > 0 && (
            <details>
              <summary>
                {rest.filter((c) => c.status === "confirmed").length} confirmed
                {rest.some((c) => c.status === "not_applicable") &&
                  notApplying(rest)}
              </summary>
              <ul className="checks">{rest.map(check)}</ul>
            </details>
          )}
        </section>

        <section aria-labelledby="values">
          <h2 id="values">Values to post</h2>
          <ul className="values">
            {amounts.map(([key, name, value]) =>
              row(
                `value:${key}`,
                "value",
                <>
                  <span className="name">{name}</span>
                  <span className="figure">{value}</span>
                </>,
              ),
            )}
          </ul>
        </section>

        {doc?.lines && doc.lines.length > 0 && (
          <section aria-labelledby="lines">
            <h2 id="lines">Lines</h2>
            <ul className="lines">
              {doc.lines.map((line, i) =>
                row(
                  `line:${i}`,
                  "line",
                  <>
                    <span className="name">
                      {line.article?.value ?? "no article code"}
                      <small>{line.description?.value}</small>
                    </span>
                    <span className="figure">
                      {decimal(line.quantity?.value)} × {decimal(line.unit_price?.value)}
                    </span>
                    <span className="figure">{money(line.net?.value, values?.currency)}</span>
                  </>,
                ),
              )}
            </ul>
          </section>
        )}

        <section aria-labelledby="orders">
          <h2 id="orders">Orders</h2>
          <dl className="pairs">
            <div>
              <dt>On the invoice</dt>
              <dd>{detail.orders.named.join(", ") || "none"}</dd>
            </div>
            {detail.orders.link && (
              <div>
                <dt>Found by the order search</dt>
                <dd>
                  {detail.orders.link.order_numbers.join(", ")}
                  <small>{detail.orders.link.reason}</small>
                </dd>
              </div>
            )}
            {detail.orders.billed.length > 0 && (
              <div>
                <dt>Booked against</dt>
                <dd>{detail.orders.billed.join(", ")}</dd>
              </div>
            )}
          </dl>
        </section>
        {children}
      </div>
    </div>
  );
}
