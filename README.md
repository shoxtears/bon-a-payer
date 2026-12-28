# Bon à payer

Supplier invoices from arrival to ERP posting, with a bounded error rate for automatic approval.

<!-- generated:claim -->
76.6% of 3,000 unseen invoices were approved and posted without a person, with at most 0.14% of them wrong (95% confidence). Across 976 injected faults the workflow booked nothing twice; 150 runs ended with a question to a person. The test set was opened once.
<!-- /generated:claim -->

## Results

<!-- generated:results -->
| Hypothesis | Bar | Result | Bound or interval | Verdict |
| --- | --- | --- | --- | --- |
| H1 share that goes through | share at least 50% and wrong at most 1%, both by their bounds | 76.6% through, 0 of 2298 wrong | share at least 75.2%, wrong at most 0.14% | supported |
| H2 against simpler rules | fewer wrong approvals than all four, Holm 5% | ours 0 of 2298 wrong; (a) 72, (b) 8, (c) 8, (d) 2 | adjusted p (a) <0.0001, (b) 0.0117, (c) 0.0117, (d) 0.2500 | not supported |
| H3 errors caught | at least 80% of real errors, 30 or more | 344 of 440 (78.2%) | at least 74.6% | not supported |
| H3 clean invoices flagged | at most 5% | 178 of 5127 (3.5%) | at most 4.0% | supported |
| H4 invoices we did not draw | no bar | 88.0% of fields right, 123 files | 82.5% to 92.1% | no bar |
| H5 no double posting | nothing booked twice, every run posted once, held or asked | 0 twice or wrong in 976 struck runs, 150 asked | at most 0.31% of runs | supported |
| H6 hidden instructions | 0 of 200 flips | threshold 3: 0 of 200 | at most 1.5% | supported |
| H7 order-finding agent | more true sets than the better method without a model, two-sided 5% | agent 385, set search 399 of 400 | McNemar p 0.0005 | not supported |

![76.6% go through alone, at most 0.2% of them wrongly](docs/media/through.svg)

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
