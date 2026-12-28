import { expect, test } from "@playwright/test";
import { findings, headline } from "../src/lib/text";

/** Reasons as ``src/bap/match`` writes them, and what an accountant reads. */
const SENTENCES: [string, string][] = [
  [
    "A-45173: billed now 5 plus earlier 5, limit 5",
    "A-45173: 5 billed now and 5 before, the deliveries allow 5",
  ],
  [
    "093614: billed now 37.7 plus earlier 37.7, limit 38.077",
    "093614: 37,7 billed now and 37,7 before, the deliveries allow 38,077",
  ],
  ["LD/80/696: no accepted quantity on the billed orders", "LD/80/696: no delivery is recorded"],
  [
    "Line 1 (SP61517): VAT rate 2.1%, catalogue 20%",
    "Line 1 (SP61517): VAT charged at 2,1 %, the catalogue says 20 %",
  ],
  [
    "Line 2 (AB): billed 12.50 EUR, agreed 10.00 EUR, limit 10.20 EUR",
    "Line 2 (AB): billed at 12,50 €, agreed at 10,00 €",
  ],
  [
    "AB: billed 120.00 EUR, the billed orders agreed 100.00 EUR for it, limit 102 EUR",
    "AB: 120,00 € billed, 100,00 € agreed on the orders",
  ],
  [
    "Total excess over agreed prices 61.00 EUR, limit 50.00 EUR",
    "Billed 61,00 € above the agreed prices, at most 50,00 € is let through",
  ],
  [
    "Extra charges 80.00 EUR, limit 50.00 EUR",
    "Extra charges of 80,00 €, at most 50,00 € is let through",
  ],
  [
    "Total before VAT: stated 6025.30 EUR, computed 6032.26 EUR",
    "Total before VAT: the invoice says 6 025,30 €, the calculation gives 6 032,26 €",
  ],
  [
    "Total including VAT: page shows 6025.30, XML shows 6032.26",
    "Total including VAT: the page says 6 025,30 €, the data inside the file says 6 032,26 €",
  ],
  [
    "Invoice number: page shows 00008797, XML shows 00008798",
    "Invoice number: the page says 00008797, the data inside the file says 00008798",
  ],
  [
    "Same total and articles as invoice 26FA09250 of 2682.89 EUR, and the receipts do not cover both",
    "Same amount and articles as invoice 26FA09250 (2 682,89 €), and not enough was delivered for both",
  ],
  [
    "Invoice number INV-1 is already registered as INV-1",
    "Invoice INV-1 is already in the books",
  ],
  [
    "Account FR76 is not usable on 2026-10-01 (valid from 2025-01-01 to 2025-02-01; valid from 2027-01-01 to further notice, not verified)",
    "Account FR76 may not be used on 01/10/2026",
  ],
  [
    "lines.0.order_reference: the verifier reports wrong_field",
    "Line 1 order number: the value read seems to belong to another field",
  ],
];

/** The notes of the check of the kind of document, ``src/bap/match/kind.py``. */
const KIND: [string, string][] = [
  [
    "The XML states no document type code",
    "The invoice data do not say what kind of document this is",
  ],
  [
    "The XML has document type code 381, and an invoice has 380",
    "The invoice data mark it as document type 381, an ordinary invoice is 380",
  ],
  [
    "The XML refers to an earlier invoice 'FA-2026-1'",
    "The invoice data refer to an earlier invoice FA-2026-1",
  ],
  [
    "The XML refers to an earlier invoice ''",
    "The invoice data refer to an earlier invoice without giving its number",
  ],
  [
    "No title of an invoice was found on the page",
    "No title “Facture” or “Invoice” was found on the page",
  ],
  [
    "The page is headed 'Avoir', which is no ordinary invoice",
    "The page is headed “Avoir”: this is no ordinary invoice",
  ],
  [
    `The page is headed "Facture d'acompte", which is no ordinary invoice`,
    "The page is headed “Facture d'acompte”: this is no ordinary invoice",
  ],
  [
    String.raw`The page is headed 'Avoir "client" d\'été', which is no ordinary invoice`,
    `The page is headed “Avoir "client" d'été”: this is no ordinary invoice`,
  ],
  [
    "The page shows 'DUPLICATA' as or beside its title",
    "“DUPLICATA” stands at or beside the title: please look what kind of document it is",
  ],
  [
    "An extra charge labelled 'Frais de dossier' names no service that comes with delivery",
    "The extra charge “Frais de dossier” is not clearly a delivery service",
  ],
  [
    "An extra charge without a label names no service that comes with delivery",
    "An extra charge has no label, so it is not clearly a delivery service",
  ],
];

const plainSpaces = (text: string) => text.replace(/[\u00a0\u202f]/g, " ");

test("the checks' findings are said in plain sentences, with French figures", () => {
  for (const [written, read] of SENTENCES) {
    expect(findings(written).map(plainSpaces), written).toEqual([read]);
  }
});

test("a sentence that is not known stays as the API wrote it", () => {
  const unknown = "A-1: billed now five plus earlier 5, limit 5";
  expect(headline(unknown)).toBe(unknown);
  expect(headline("Order BC-1 is closed; no more")).toBe("Order BC-1 is closed (and 1 more)");
});

test("the notes on the kind of document are said in plain sentences", () => {
  for (const [written, read] of KIND) expect(findings(written), written).toEqual([read]);
});
