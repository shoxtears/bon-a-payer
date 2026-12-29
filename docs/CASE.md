# Case: Maison Vasseur

Maison Vasseur is a fictional company, invented for this project. The invoices are generated. The measurements are real and can be repeated.

## The customer

A distributor of household goods with 60 people. 1,200 supplier invoices a month, two accountants, and an ERP from another decade: a REST interface without idempotency keys, free-text search, bookings that sometimes appear half a minute after the connection broke.

Since 1 September 2026 every company in France must be able to receive electronic invoices. Large and mid-sized companies must already issue them; small, medium and micro companies must from 1 September 2027 ([Ministry of the Economy](https://www.economie.gouv.fr/tout-savoir-sur-la-facturation-electronique-pour-les-entreprises)). Until then, and for foreign suppliers after it, structured files, PDFs and scans arrive side by side.

## What they ask

The finance director does not ask whether software can read an invoice. The questions are:

1. How many invoices can go through without anyone looking, if at most one in a hundred of those may be wrong?
2. Who carries the risk when the error rate is not what was promised?
3. What happens when the ERP does not answer in the middle of a posting?

## Agreed before the start

| Question | Measure | Bar |
|---|---|---|
| 1 | share approved alone at the 1% stop, on invoices nobody has seen | at least half, with 95% confidence |
| 2 | wrong approvals among them, upper bound | at most 1% |
| 3 | invoices booked twice, or lost without a person knowing | none in the fault matrix |
| cost of 3 | postings that end with a question to a person | reported, no bar |

The bars were written into [the protocol](PREREGISTRATION.md) before the test data existed.

## What came out

<!-- generated:case-results -->
| Question | Version | Measured | Bar | Verdict |
| --- | --- | --- | --- | --- |
| 1. Share approved alone at the 1% stop | 1 | 76.6%, at least 75.2% | at least half | met |
| 2. Wrong approvals among them | 1 | 0 of 2298, at most 0.14% | at most 1% | met |
| 3. Booked twice, or lost | code at 5cb0a98 | 0 booked twice and 0 lost in 976 injected faults | none | met |
| Cost of 3: questions to a person | code at 5cb0a98 | 149 runs, and 170 held | no bar | no bar |
| H8. Documents of unseen kinds approved | 2 | 100 of 500, at most 23.2% | at most 5.0% by the upper bound | not met |

76.6% of 3,000 unseen invoices were approved without a person, with at most 0.14% of them wrong (95% confidence). Across 976 injected faults the workflow booked nothing twice; 319 runs ended with a person, 149 of them with a question and 170 held.

![76.6% of the usual invoices were approved without a person, 0 of them wrongly; of unseen kinds, version 1 approved 324 of 500, version 2 approved 100](media/approved.svg)

**Where it fails.** The bound holds for the kinds of problem in the calibration data. A new kind of document is outside it.

| Documents | Should be approved | Approved by version 1 | Approved by version 2 |
| --- | --- | --- | --- |
| 500 documents of five new kinds, unknown to both versions | none | 324 | 100 |
| 85 credit notes and late payment penalties, known when version 2 was written | none | 76 | 0 |
| 300 ordinary invoices with unusual wording | all | 205, 1 wrong | 36, 0 wrong |

Version 2 was built to stop the old kinds. On the new ones it missed its own bar of 5%. Where a title, a stamp or the XML code names the kind, 0 of 378 got through. Where none of these does, 100 of 122 did: the program reads neither sentences nor the amount due, which was zero on 21 of them. The last row is the price: more ordinary invoices go to a person.

The full report: [EVALUATION.md](EVALUATION.md).
<!-- /generated:case-results -->

## The gap, and what would close it

Every document that got through had passed all that Maison Vasseur asks of an invoice today: an order, a goods receipt for every line, the agreed price, the right VAT, and no earlier invoice for the same goods. All of it was true. The goods had been ordered and had arrived. Only the claim was missing: the supplier wrote in a sentence that the goods were free or on deposit, or that the document was void or no invoice yet, and no check reads sentences. Some of these documents also stated an amount due of zero, and no check reads that figure either.

So "only known suppliers" and "an order and a goods receipt for every line" are in place and do not help here. What a company would add:

| Control | What it does about this gap | State |
|---|---|---|
| Read the amount due, and hold the invoice when it is not the total less what was already settled | Stops the documents that say in a figure that nothing is owed, not those that say it only in words | not built, not tested |
| A person reads a random sample of the approved invoices every week | Finds a new kind after the fact, and says how common it is | part of the rollout below |
| The supplier's monthly statement against the ledger | Shows a booking that the supplier does not claim. It works only if nothing is paid before | not built |
| A person approves the first invoices of each supplier | Catches a supplier who always sends such documents, not one who does it now and then | not built |
| A limit on the amount that is approved alone | Makes each error smaller, not rarer | not built |

Holding every invoice with a sentence that the program cannot explain was tried on the development set and left out, because fewer than one in ten invoices then went through alone ([protocol, section 8](PREREGISTRATION.md)). A model that is asked whether any sentence takes the claim back is the next idea. It is not tested, and it would need new kinds that nobody has seen.

## Rollout

1. **Shadow**, four weeks. The system reads and decides and posts nothing. The accountants work as before. Each difference between its decision and theirs is a labelled case, and these cases calibrate the threshold. The generated data of this project gives a starting point and no guarantee for the customer's invoices.
2. **Assisted**, until every kind of problem has turned up at least once. The system fills in the posting and shows where each value stands on the page. A person approves.
3. **Automatic** at the 1% stop. Everything with a failed check or too many open ones still goes to a person. A random sample of the approved invoices is checked by a person every week, because the bound has to be kept honest. The kill switch belongs to the head of accounting.

Back to assisted when the checks start to answer differently than on the calibration invoices (the drift test of the evaluation; the running system raises no alarm), when the weekly sample finds more wrong approvals than the bound allows, or when a supplier group changes its invoices.

## What it is worth

A formula, not a result:

`hours saved a month = invoices × share approved alone × minutes per invoice / 60 − review sample × minutes per check / 60`

With 1,200 invoices and 6 minutes each (an assumption to be replaced by the customer's own measurement) every ten points of straight-through rate are 12 hours a month before the review sample. A wrong approval costs the time to reverse a booking, and in the worst case the amount of the invoice; the report gives the euros at risk.

## What it does not do

- It approves and posts. Paying is a separate process with its own controls.
- It does not find fraud that agrees with the books: a supplier who delivers bad goods and bills them correctly passes.
- It was not run on a real company's invoices.
