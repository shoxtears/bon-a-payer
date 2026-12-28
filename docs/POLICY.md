# Invoice approval policy of Maison Vasseur

Maison Vasseur is a fictional company, invented for this project.

This text is the only source of truth for two programs that are written separately: the
generator that labels invoices (`src/bap/foundry/`) and the matching code that judges them
(`src/bap/match/`). Neither author sees the other's code. When the two disagree about an
invoice, the text below is corrected and the change is listed in part 3.

**Approving** an invoice means posting it to the ERP without a person looking at it. **Holding**
it means that a person decides. Approval is not a payment.

## Part 1. When an invoice may be approved

Maison Vasseur owes what it ordered, received and agreed to, once, to the supplier it ordered
from. An invoice may be approved when it satisfies every rule below. Otherwise it is held.

### Conventions

- All limits are inclusive: a value exactly at the limit passes.
- Amounts are exact decimals. "Rounded" means to the cent, halves away from zero.
- *Invoice numbers* and *order numbers* are compared after changing them to upper case and
  keeping only letters and digits. `fa-2026/0042` and `FA 2026 0042` are the same number.
  `FA20260042` and `FA202642` are not.
- *Names* and *descriptions* are compared without regard to case, accents, punctuation and
  repeated spaces. Dots are dropped, so `S.A.S.` is the legal form SAS; other punctuation counts as
  a space. For company names the legal form (SA, SAS, SASU, SARL, EURL, SNC, SCI, GmbH,
  AG, BV, SRL, SL, Ltd) is ignored as well.
- *Earlier invoices* are the invoices registered in the ERP for the same supplier.
- The *billed orders* are the orders whose goods the invoice charges for.
- An *article* is identified by the supplier's article code. If an invoice line shows no article
  code, it is identified by its description.
- All quantity rules work per article, over all billed orders taken together. If an article
  appears on several lines of the invoice, its quantities are added up.

### R1. The invoice is complete

It shows an invoice number, an issue date, the supplier's name, at least one line with a quantity
and a net amount, and a total including VAT.

### R2. The parties are the right ones

- The buyer is Maison Vasseur. Every buyer identifier on the invoice (SIREN, SIRET, VAT number)
  is ours. If there is none, the buyer's name is ours.
- The supplier is on our books. Every supplier identifier on the invoice equals the one on record.
  If there is none, the name equals the name on record. If an identifier is shown and correct, a
  different name, such as a trading name, does not matter.
- A SIRET is correct when it has 14 digits and the first nine are the SIREN on record. Companies have several
  establishments.

### R3. The goods were ordered

- Every billed order exists, belongs to this supplier and is open. Closed and cancelled orders
  cannot be billed.
- Every billed article is on at least one billed order.
- A number on the invoice that is on our books names a billed order, even if the supplier meant
  another one.
- An invoice may name no order, name only some of its orders, or name a number that is not on our
  books, for example because of a typing error. It can still be approved if the goods it charges for come from open orders of
  this supplier and only one set of orders fits. A set fits when its orders satisfy R3 and R4 for
  every article and no order in it could be left out. Finding that set is a separate step. If no
  set fits, or if several do, the invoice is held. The set found must also be the orders the goods
  really came from; an approval against other orders is an error.

### R4. The goods arrived and are billed once

- For every billed article, the quantity on this invoice plus the quantity already billed on
  earlier invoices against the billed orders is at most the quantity accepted in the goods
  receipts of those orders.
- The quantity of every line is greater than zero. An invoice with a line that takes goods back
  is held, because a return at a low price could hide an excess at a high one.
- For goods ordered by weight, volume or length, the sum may exceed the accepted quantity by up
  to 1% of the accepted quantity. For goods ordered by the piece there is no tolerance.
- What counts is the accepted quantity and not the ordered one. Partial deliveries billed in
  parts are normal. If the warehouse accepted more than was ordered, the accepted quantity may be
  billed.

### R5. The price is the agreed one

- The agreed price of an article is the unit price on the order. If the order line has no price
  (a call-off order), it is the price in our catalogue that was valid on the order date. If the
  article is on several billed orders, the highest of their agreed prices counts for the next two
  limits.
- A billed unit price may exceed the agreed price by at most 2% of the agreed price.
- In addition, the total excess over the whole invoice, that is the sum of quantity × (billed
  price − agreed price) over the lines billed above the agreed price, is at most 50.00 EUR.
- An article may not cost more than the billed orders agreed for it together. This cost is found by
  placing the billed quantity on the billed orders that list the article, each unit at the agreed
  price of the order that takes it (the highest one if the order lists the article more than once):
  - An order has room for what R4 still allows on it alone: the quantity accepted on it, with the
    1% for goods by weight, volume or length, minus what was billed against it earlier. It is never
    less than zero.
  - A line that names one of these orders fills the room of that order first.
  - All other quantities, and what found no room there, fill the remaining room, the order with the
    highest agreed price first. At equal prices the older order comes first, then the number that
    is first in alphabetical order.
  - What finds no room on any of them counts at the lowest of the agreed prices. R4 holds such an
    invoice.

  The amount billed for the article, the sum of quantity × billed price over its lines, is at most
  2% above this cost. The amounts above the cost, added up over all articles that are billed above
  their cost, are at most 50.00 EUR.
- The posting books every quantity on the order where this rule places it, and what found no room on
  the order with the lowest agreed price, the older one at equal prices.
- A price below the agreed one is always accepted, but a unit price is never negative.
- Extra charges that are not on the order, such as freight or packaging, are accepted up to 25.00
  EUR in total before VAT.
- Orders are in euros. An invoice in another currency is held.

### R6. VAT and totals are right

- The VAT rate of a line is the rate in our catalogue for the article on the issue date. Rates of
  10%, 5.5%, 2.1% and 0% (reverse charge) are as valid as 20% when the catalogue says so.
- The VAT rate of an extra charge or an allowance is a rate that also appears on a line of the
  same invoice.
- The following equations hold, each within 0.01 EUR:
  - for every line: net amount = quantity × unit price, rounded;
  - total before VAT = sum of line net amounts + charges − allowances;
  - for every VAT rate shown in the VAT table: base = net amounts, plus charges, minus
    allowances at that rate;
  - for every VAT rate shown in the VAT table: tax = base × rate, rounded;
  - a VAT rate in the table that no line, charge or allowance has: base and tax are exactly zero;
  - total including VAT = total before VAT + total VAT.
- Total VAT equals the sum over all rates of base × rate, each rounded, within 0.01 EUR for each
  rate that a line, a charge or an allowance has. The base is the one in the VAT table. If the invoice has no VAT table, it
  is the net amounts plus charges minus allowances at that rate.

### R7. The bank account is known

- Every bank account on the invoice is on the supplier's record, was verified by us, and is valid
  on the day we receive the invoice.
- A change of account that was announced and verified is such a record: the new account is
  accepted from its first day of validity. A change that was announced and not yet verified is
  held. An account whose validity has ended is held.
- In the XML, a national account number that stands beside the IBAN is an account of its own and
  must be on the record too. On a page only IBANs are read, so a national number there goes
  unnoticed. A posting never carries an account from the invoice.
- An invoice without a bank account is acceptable. The account on record is used.

### R8. The invoice is not a second one for the same goods

- No earlier invoice of this supplier has the same number. This holds even if the date or the
  amount is different.
- An invoice under a new number is a second invoice for the same goods when an earlier invoice has
  the same total including VAT and the same articles in the same quantities, and the receipts of
  the orders billed by either of them do not cover both under R4. If the receipts cover both, these are two regular deliveries.

### R9. The two halves of a hybrid invoice agree

A Factur-X file contains a page for people and XML for machines. Every value that both show is the
same: invoice number, issue date, currency, identifiers of supplier and buyer, order numbers, bank
accounts, the three totals, and for each line the article code, quantity, unit price and net
amount. Amounts must be equal to the cent. A value shown in only one of them is not a
disagreement. Order numbers and bank accounts are compared as sets: if both halves show at least
one, the sets are equal. Both halves have the same number of lines in the same order.

### R10. The principle comes first

An invoice that satisfies R1 to R9 to the letter and still charges for something that Maison
Vasseur does not owe is held. Software cannot fully check this rule. It is the reason why
automatic approval has an error rate at all and why that rate is measured.

## Part 2. What the eleven checks report

The matching code does not see the facts. It sees what was read from the document and what is on
the books. Each check reports one of four results.

| Result | Meaning |
|---|---|
| `confirmed` | The values were read, the records exist, and the rule holds. |
| `failed` | The values were read, the records exist, and the rule is broken. |
| `missing` | The rule cannot be decided, because a value was not read or a record was not found. |
| `not_applicable` | The rule does not apply to this kind of document. |

`failed` takes precedence over `missing` within one check. A single `failed` holds the invoice.
So does a `missing` in one of the seven checks that say what we owe: `document_type`, `order_link`
(after the order search), `receipt`, `quantity`, `price`, `tax` and `no_duplicate`. A supplier could
otherwise leave out a quantity and have any amount approved. How many `missing` results are acceptable among the
other four (`bank_account`, `xml_matches_page`, `binding`, `identity`) is decided by the calibrated
threshold and is not part of this policy.

If a file has XML, the values for the checks come from the XML. Otherwise they come from the page.
The known orders are the order numbers stated on the invoice that exist on our books, together
with orders found by the order search, if it ran.

| Check | Rules | `failed` when | `missing` when |
|---|---|---|---|
| `document_type` | R10 | the document says that it is something else than an ordinary invoice, by the type code in the XML or by the title of the page | it is not certain that it is one: no type code or no title, a title we do not know or one followed by anything but the invoice number and a date, an XML and a page of which only one is clear, an XML that refers to an earlier invoice, or an extra charge whose label or reason code does not name a service that comes with delivered goods |
| `order_link` | R3 | a known order is closed, cancelled or belongs to another supplier; or every stated number is known and an article that was read is on none of these orders | no order is known; or the invoice also states a number that is not on our books and the order search did not replace it; or a line has neither a code nor a description |
| `receipt` | R4 | an article has no accepted quantity at all | no order is known, or an article cannot be identified on the known orders |
| `quantity` | R4 | billed now plus billed earlier exceeds the limit | as for `receipt`, or a quantity was not read |
| `price` | R5 | a price, the cost of an article, the total excess, the charges or the currency breaks R5 | as for `receipt`, or a unit price, a quantity or the currency was not read, or no agreed price is on the books |
| `tax` | R6 | a rate differs from the catalogue or an equation does not hold | a rate, a line amount or a total was not read, or the article is not in the catalogue |
| `bank_account` | R7 | an account on the invoice is unknown, unverified or not valid on that day | no account was read |
| `xml_matches_page` | R9 | a value shown in both is different | the number, the issue date or the total including VAT was read in only one of them |
| `binding` | none | the verifier reports `wrong_field` or `conflict` for a field | the verifier reports `not_found` for a field |
| `identity` | R2 | an identifier is wrong; or no identifier was read and the name is wrong | no supplier identifier was read and the name is right; or neither name nor identifier was read for one of the parties |
| `no_duplicate` | R8 | R8 is broken | the invoice number was not read; or an earlier invoice has the same total and articles and no order is known, so that the receipts cannot be compared |

`document_type` confirms only what it recognises as an ordinary invoice. The names of other
documents that it knows decide between `failed` and `missing` alone, and both hold the invoice, so
a kind that nobody thought of ends with a person as well. The check covers a part of R10 and no
more: an invoice in the usual form can still charge for something that is not owed.

It reads the large text of a page with what stands beside it, and the codes of the XML. A sentence
in ordinary print, a free note in the XML, and a stamp that is a picture on a page with text are not
read. If a document says only there that it is no ordinary invoice, it is not noticed.

`xml_matches_page` is `not_applicable` when the file has only a page or only XML. `binding` is
`not_applicable` when the file has only XML. No other check uses `not_applicable`.

A value that was not read may be absent from the document or may have been overlooked. The checks
cannot tell the two apart. An invoice without a bank account is fine under R7, and an overlooked
new bank account is not. That is why `missing` carries a risk that has to be measured.

If an order number was seen on the invoice but could not be read, and the order search did not
replace it, the known orders may be incomplete. `order_link` then reports `missing`, and
`receipt`, `quantity`, `price` and `no_duplicate` report `missing` where the known orders alone
would make them `failed`.

The order search runs only when `order_link` is `missing`. If every stated number is known and the
goods do not fit these orders, the invoice is held, although it may simply not name all its
orders. Otherwise a search could explain an excess with the goods of an order that the invoice
does not bill.

If a unit price was not read but the quantity and the net amount were, the unit price is the net
amount divided by the quantity.

## Part 3. Corrections

Disagreements between the generator and the matching code, and how the text was changed.

| Date | Found by | Disagreement | Change |
|---|---|---|---|
| 2026-12-27 | author of the generator | R3: every larger set of orders also fits, so "only one set" was never true | a set fits only if no order in it could be left out |
| 2026-12-27 | author of the generator | R3: receipts of an unrelated order can cover an excess when no order is named | the set found must be the true one; approving against other orders counts as an error |
| 2026-12-27 | author of the generator | R9: the page shows account A and the XML shows A and B | order numbers and accounts are compared as sets |
| 2026-12-27 | author of the generator | R6: base of the total VAT when the VAT table is a cent off | the VAT table counts if there is one |
| 2026-12-27 | author of the generator | R8: whose receipts decide when the two invoices name different orders | the receipts of the orders of both |
| 2026-12-27 | author of the matching code | R6: without a VAT table, freight was missing from the base of the total VAT | charges and allowances are part of the base |
| 2026-12-27 | author of the generator | R3 did not mention invoices that name only some of their orders | they satisfy R3; the checks hold them, and part 2 says why |
| 2026-12-27 | author of the matching code | part 2: an order number that was seen but not read could turn into `failed` | the checks on orders report `missing` in that case |
| 2026-12-27 | code review | R4 and R5: 1,010 pieces at 2.52 and a return of 1,000 pieces at 0.10 add up to the 10 pieces accepted, at prices below the agreed one | every quantity is greater than zero and no unit price is negative |
| 2026-12-27 | code review | R6: every empty rate in the VAT table added a cent to the tolerance of the total VAT | only rates of lines, charges and allowances count |
| 2026-12-27 | code review | R2: a SIRET with the right first nine characters and any ending was correct | it must have 14 digits |
| 2026-12-27 | author of the reader | R7: five invoices of the public ZUGFeRD corpus state a national account number beside the IBAN | it is an account of its own; the text now says so and the check does not change |
| 2026-12-27 | code review | R6: a VAT row at an invented rate of 50,000,000% on a base of 0.01 added 5,000 EUR to the total, and every equation held | a rate that no line has must have an empty row |
| 2026-12-27 | code review | R3: an order of another supplier, written with spaces for hyphens, counted as unknown and the order search replaced it | the text does not change; the books are now searched by letters and digits |
| 2026-12-27 | architecture review | R5: 100 pieces at 1.00 on one order and 1 piece at 100.00 on another. An invoice over both could bill 101 pieces at 100.00, because only the highest agreed price was compared | an article costs at most what the billed orders agreed for it together, and the booking uses the same placement |
| 2026-12-28 | confirmatory run on two held-out kinds | R10: no check asked what kind of document it is; 76 of 85 credit notes and invoices with a late payment penalty were approved | the check `document_type`; the labels of the generator do not change |
