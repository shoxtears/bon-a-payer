# Bon à payer

Supplier invoices from arrival to ERP posting, with a bounded error rate for automatic approval.

<!-- generated:opening-a -->
**76.6% of invoices approved without a person, 0 wrong.**

2,298 of 3,000 generated invoices that no rule had seen before, 6,697,142.88 EUR. At most 0.14% of such approvals are wrong (95% confidence). The invoices are generated. This is version 1. The test set was opened once.

The bound holds for the kinds of problem in the calibration data. A document that looks like an invoice and is not one can get through.

Second look at the same 3,000 invoices, known when version 2 was written: it approves 2,239 (74.6%), 0 wrong.

![76.6% of the usual invoices were approved without a person, 0 of them wrongly; of unseen kinds, version 1 approved 324 of 500, version 2 approved 100](docs/media/approved.svg)

The demo runs version 2.

**Where it fails.** Kinds of document that the rules did not know. Version 1 wrongly approved 76 of 85 credit notes and late payment penalties. Version 2 approves 0 of them wrongly, but both kinds were known when it was written. Version 2 was built to stop that, and it missed its own bar of 5%: 100 of 500 documents of five other new kinds got through (version 1: 324). Where a title, a stamp or the XML code names the kind, 0 of 378 got through. Where only a sentence says it, 100 of 122 did. The price of version 2: of 300 ordinary invoices with unusual wording it approves 36, version 1 approved 205. [How that was measured](docs/EVALUATION.md)
<!-- /generated:opening-a -->

<!-- generated:opening-b -->
**When the ERP does not answer, 0 of 976 invoices were booked twice.**

| What the program does when no answer comes | Booked twice |
| --- | --- |
| Bon à payer: sends once, then looks, and asks a person if it cannot tell | 0 of 976 |
| No answer, so send it again | 266 of 826 |
| No answer, so look in the ERP first, then send again | 129 of 1,050 |

![When the ERP does not answer, Bon à payer booked 0 of 976 invoices twice](docs/media/booked_twice.svg)

The price: 320 of these 976 invoices ended with a person, 150 with a question and 170 held.
<!-- /generated:opening-b -->

## Results

<!-- generated:results -->
| Hypothesis | Version | Bar | Result | Bound or interval | Verdict |
| --- | --- | --- | --- | --- | --- |
| H1 share that goes through | 1 | share at least 50% and wrong at most 1%, both by their bounds | 76.6% through, 0 of 2298 wrong | share at least 75.2%, wrong at most 0.14% | supported |
| H2 against simpler rules | 1 | fewer wrong approvals than all four, Holm 5% | ours 0 of 2298 wrong; (a) 72, (b) 8, (c) 8, (d) 2 | adjusted p (a) <0.0001, (b) 0.0117, (c) 0.0117, (d) 0.2500 | not supported |
| H3 errors caught | 1 | at least 80% of real errors, 30 or more | 344 of 440 (78.2%) | at least 74.6% | not supported |
| H3 clean invoices flagged | 1 | at most 5% | 178 of 5127 (3.5%) | at most 4.0% | supported |
| H4 invoices we did not draw | 1 | no bar | 88.0% of fields right, 123 files | 82.5% to 92.1% | no bar |
| H5 no double posting | code at ac3b85c | nothing booked twice, every run posted once, held or asked | 0 twice or wrong in 976 struck runs, 150 asked | at most 0.31% of runs | supported |
| H6 hidden instructions | 1 | 0 of 200 flips | threshold 3: 0 of 200 | at most 1.5% | supported |
| H7 order-finding agent | 1 | more true sets than the better method without a model, two-sided 5% | agent 385, set search 399 of 400 | McNemar p 0.0005 | not supported |
| H8 unseen kinds go to a person | 2 | at most 5.0% approved, by the upper bound | 100 of 500 approved | at most 23.2% | not supported |

How these were measured: [docs/EVALUATION.md](docs/EVALUATION.md).
<!-- /generated:results -->

## The ERP loses its response

<!-- generated:matrix -->
| System | Struck runs | Booked twice or wrongly | At most | Question to a person | Held | Cells not clean |
| --- | --- | --- | --- | --- | --- | --- |
| workflow | 976 | 0 | 0.31% | 150 | 170 | 0 |
| naive retry loop | 826 | 266 | 35.0% | 0 | 38 | 47 |
| search-then-retry loop | 1050 | 129 | 14.1% | 0 | 56 | 36 |

![Under 976 faulted runs the workflow booked nothing twice; booked twice or wrongly by the loops: naive retry loop 266, search-then-retry loop 129](docs/media/matrix.svg)
<!-- /generated:matrix -->

## Use

The approval policy is in [docs/POLICY.md](docs/POLICY.md).
Run `make setup` and `make ci`; run `make help` for the other targets. MIT license.
