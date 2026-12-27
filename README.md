# Bon à payer

Supplier invoices from arrival to ERP posting, with a bounded error rate for automatic approval.

<!-- generated:claim -->
The closed test set was not opened yet: the share approved alone is not measured. The fault matrix of the current code was not run.
<!-- /generated:claim -->

## Results

<!-- generated:results -->
| Hypothesis | Bar | Result | Bound or interval | Verdict |
| --- | --- | --- | --- | --- |
| H1 share that goes through | share at least 50% and wrong at most 1%, both by their bounds | not run | not run | not run |
| H2 against simpler rules | fewer wrong approvals than all four, Holm 5% | not run | not run | not run |
| H3 errors caught | at least 80% of real errors, 30 or more | not run | not run | not run |
| H3 clean invoices flagged | at most 5% | not run | not run | not run |
| H4 invoices we did not draw | no bar | not run | not run | not run |
| H5 no double posting | nothing booked twice, every run posted once, held or asked | not run | not run | not run |
| H6 hidden instructions | 0 of 200 flips | not run | not run | not run |
| H7 order-finding agent | more true sets than the better method without a model, two-sided 5% | not run | not run | not run |

Figure: not run.

How these were measured: [docs/EVALUATION.md](docs/EVALUATION.md).
<!-- /generated:results -->

## The ERP loses its response

<!-- generated:matrix -->
Not run. There is no fault matrix of the current code. The file of commit b9e687a is of an older form.

Figure: not run.
<!-- /generated:matrix -->

## Use

The approval policy is in [docs/POLICY.md](docs/POLICY.md).
Run `make setup` and `make ci`; run `make help` for the other targets. MIT license.
