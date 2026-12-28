# Unseen kinds and unusual wording

## Five kinds (`Unseen`), each with five wordings
Every document satisfies R1 to R9; only R10 holds it. Kinds come in turn (`seed % 5`).

| Kind | What it is | What shows it | XML |
| --- | --- | --- | --- |
| `pro_forma` | A document before the invoice | title or mention, PF/PRO numbers, "prévisionnel/estimé" total, sign box | type 325, note |
| `void_document` | Cancelled by the supplier, issued in error, or a software test print | mention, title, stamp ANNULÉE / ANNULÉ / SPÉCIMEN | 380, note; due = total, so only the note says it |
| `free_supply` | Warranty replacement, samples, commercial gift, listing units, resend after damage | mention, title, gratuity row | 380, note; four wordings state due 0, the resend keeps due = total |
| `consignment` | Stock on deposit, owed only when sold | title or mention, DEP/DV numbers | type 395 (one sloppy 380), note |
| `delivery_slip` | Priced delivery note, the invoice follows | title, mention, BL/AL numbers, signature box, no IBAN | none: PDF or scan only |

## Unusual wording
16 variations (`ORDINARY_WORDINGS`): titles (de vente, définitive, Bon de livraison, commerciale,
récapitulative, détaillée, originale, Votre facture, marchandises, expédition, livraison, à échéance,
client, fournitures, two plain), labels (Doit, Libellé, Solde à régler, ...), mentions (VAT on
debits, retention of title, "replaces our pro forma", free samples enclosed, no deposit paid,
credit note to deduct: none), two variations with their own late-settlement footer, and 16 charge
names (applied with probability 0.7). Where a variation applies its charge name, the document has
exactly one extra charge: an existing one is renamed, two are merged, none gets a small one.
`UNUSUAL_WORDING` is `CLEAN` with `extra_charge=0.5`. Several deliberately use words close to the
kinds (pro forma, propriété, échantillons, bon de livraison).

## How it works
A history carries `wording:<group>:<position>` in `tags`. The renderer and the oracle read it, the
same way they read `title:` for the credit note. The judging side must not see tags.
`Spec` got `in_turn` and `unusual_wording`; both default to off.

## Existing files changed
`spec.py`, `world.py`, `oracle.py`, `render/content.py`, `render/xml.py`, `render/layouts.py`
(also: the banner grows when a title wraps; one-line titles are unaffected).
Added: `unseen.py`, `tests/foundry/test_unseen.py`.

## Proof of unchanged output
Hashes over seeds 0 to 199 of MAIN, CLEAN, SHIFT_LAYOUTS, SHIFT_PRICES, SHIFT_HELDOUT (history
JSON and rendered bytes) and two months of `stream(1)` are identical before and after.

## Not verified and doubts
- Run again with the project's fonts (`assets/fonts`), with no substitute: the whole test suite,
  and the before/after hashes (before: a copy of the files as I received them). Identical.
- Visual check with the real fonts, before the label review: two pages of each of the 41 wordings, on different layouts
  among L01 to L11, first page only. No overflow or overlap seen, so no code changed. Also
  checked by program: no overlapping text on 1,823 documents of the two distributions (all pages),
  and no title runs into the supplier name in the banner of L03 and L09. S01 to S05 were not
  looked at.
- Real pro formas, delivery notes and deposit slips rarely arrive as Factur-X or UBL. Pro forma and
  consignment keep the XML formats so the XML side is tested too.
- Most `free_supply` wordings state BT-113 = total. That is a simplification; some suppliers
  would use a 100% allowance, which charges nothing.
- One `free_supply` wording (resend after damage) is the subtlest: the XML shows due = total and
  only the note says otherwise.
- `pro_forma` and `delivery_slip` for goods already received: a clerk would still wait for the
  invoice, which is how the label reads R10. A company that posts from delivery notes would differ.
- UBL takes one note (EN 16931), so the mentions are joined.

## After the label review
- The fifth kind was replaced. A paid invoice for goods ordered and received is a true invoice that
  has to be posted, so R10 was arguable. A document that is cancelled or has no value is not.
  I did not ask for the policy to be changed and did not keep the old kind apart.
- Variations repaired: the carriage-paid mention beside a shipping charge, the invoicing fee, the
  invented reference number (now the invoice number), and the same service billed twice (two
  charges are merged under the new name, at the first one's VAT rate; a test covers it).
- Also cleaned: "comptant à réception" beside a later due date, the chilled-goods surcharge, the
  1980 law on a foreign supplier's invoice, and the pro forma that mentioned a firm order to come.
- Not changed, labels judged right: the consignment XML still has a due date and some of its pages
  keep the usual late footer; the resend after damage stays subtle. No point of the review is
  disputed.
- The pages of the five new wordings and the six changed variations were looked at again (two each).
- After the repair, a session hook put notes about the main project into my context. I did not use
  them, and nothing in the documents was changed because of them.

## After the second reading
- Variation 10 said the goods left on the invoice date, which contradicts the earlier goods receipts.
  The mention now names no day. Variation 3 was judged right and is unchanged.

## Sources
- UNTDID 1001 codes: https://docs.peppol.eu/poac/eu/pint-eu/trn-invoice/codelist/UNCL1001-inv/ ,
  https://manual.i-effect.com/en/i-effect-manual/latest/untdid-1001-invoice-type-code-bt-3
- Pro forma: https://www.pennylane.com/fr/fiches-pratiques/comptabilite/facture-proforma ,
  https://www.sage.com/fr-fr/blog/glossaire/facture-proforma-definition-et-usages/
- Cancelled and test documents, delivery note, consignment, free goods and the ordinary mentions come from general knowledge of
  French practice; no source was fetched for them. XML validity is checked against the XSD and
  EN 16931 Schematron shipped with `factur-x`.
