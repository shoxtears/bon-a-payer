/** Where the selected check or value was seen. */

import type { components } from "@/api/schema";

type S = components["schemas"];
type Read = { value?: unknown; evidence?: S["Evidence"][] };

export type Row = { key: string; label: string; value: string; xpath: string };

const isRead = (node: unknown): node is Read =>
  typeof node === "object" && node !== null && "evidence" in node;

/** Every value below a node of an ``InvoiceDoc``, with its dotted path. */
function walk(node: unknown, path: string): [string, Read][] {
  if (isRead(node)) return [[path, node]];
  if (typeof node !== "object" || node === null) return [];
  return Object.entries(node).flatMap(([name, child]) =>
    walk(child, path ? `${path}.${name}` : name),
  );
}

const under = (path: string, prefix: string) => path === prefix || path.startsWith(`${prefix}.`);

export function evidenceOf(detail: S["Detail"], selected: string): S["Evidence"][] {
  const [kind, name = ""] = selected.split(":");
  if (kind === "check") return detail.checks.find((c) => c.name === name)?.evidence ?? [];
  const prefixes =
    kind === "line"
      ? [`lines.${name}`]
      : name === "supplier_id"
        ? ["supplier"]
        : [name];
  return [detail.page, detail.xml].flatMap((doc) =>
    walk(doc, "")
      .filter(([path]) => prefixes.some((prefix) => under(path, prefix)))
      .flatMap(([, read]) => read.evidence ?? []),
  );
}

const WORDS: Record<string, string> = {
  number: "Invoice number",
  issue_date: "Issue date",
  currency: "Currency",
  total_net: "Total before VAT",
  total_vat: "VAT",
  total_gross: "Total incl. VAT",
  siren: "SIREN",
  siret: "SIRET",
  vat_id: "VAT number",
  name: "name",
  article: "article",
  quantity: "quantity",
  unit_price: "unit price",
  vat_rate: "VAT rate",
  net: "net amount",
  order_reference: "order number",
  document_type: "Kind of document",
  preceding_invoice: "Earlier invoice",
  label: "label",
};

const GROUPS: Record<string, string> = {
  supplier: "Supplier",
  buyer: "Buyer",
  lines: "Line",
  adjustments: "Charge",
  vat_table: "VAT row",
  order_references: "Order",
  ibans: "Account",
};

export function label(path: string): string {
  const [first = "", ...rest] = path.split(".");
  const group = GROUPS[first];
  if (!group) return WORDS[first] ?? first;
  return [group, ...rest.map((part) => (/^\d+$/.test(part) ? Number(part) + 1 : WORDS[part] ?? part))]
    .join(" ")
    .trim();
}

/** The values of an XML file with where each stands. */
export function xmlRows(doc: S["InvoiceDoc"]): Row[] {
  return walk(doc, "").flatMap(([path, read]) =>
    (read.evidence ?? []).map((seen, i) => ({
      key: `${path}:${i}`,
      label: label(path),
      value: seen.text,
      xpath: seen.xpath ?? "",
    })),
  );
}
