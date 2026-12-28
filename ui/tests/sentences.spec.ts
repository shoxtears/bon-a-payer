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
