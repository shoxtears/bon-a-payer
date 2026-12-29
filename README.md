# Bon à payer

A mid-size company gets hundreds of supplier invoices a month. Someone compares each one with the order and the delivery, and a mistake or a double booking costs money.

Bon à payer reads each invoice, checks it against orders, deliveries and earlier invoices, and posts it to the accounting system (the ERP) if everything fits. If something does not fit or is unclear, a person gets the case with the reason and the place on the page.

<!-- generated:opening-a -->
**About three quarters of invoices approved without a person, 0 wrong.** On 3,000 generated invoices version 1 approved 2,298 (76.6%, €6.7 million) and version 2, which the demo runs, 2,239 (74.6%). At most 0.14% of version 1's approvals are wrong (95% confidence).

Version 1's figure is the registered one. The test set was opened once. Version 2's is a second look at the same set, which was known when it was written.

A document that only looks like an invoice can get through: [Where it fails](#where-it-fails).

![76.6% of the usual invoices were approved without a person, 0 of them wrongly; of unseen kinds, version 1 approved 324 of 500, version 2 approved 100](docs/media/approved.svg)
<!-- /generated:opening-a -->

<!-- generated:opening-b -->
**0 of 976 runs with an injected fault booked an invoice twice.** The faults are lost answers, killed workers, repeated deliveries, refusals and a second invoice for the same goods.

| What the program does | Booked twice, all faults | Where the ERP gave no answer |
| --- | --- | --- |
| Bon à payer: sends once, then looks, and asks a person if it cannot tell | 0 of 976 | 0 of 192 |
| No answer, so send it again | 266 of 826 | 172 of 240 |
| No answer, so look in the ERP first, then send again | 131 of 1,050 | 93 of 336 |

![Bon à payer booked an invoice twice in 0 of 976 runs with an injected fault](docs/media/booked_twice.svg)

The price: 319 of these 976 runs ended with a person, 149 with a question and 170 held. In 144 of the held ones a second invoice claimed the same goods, and one of the two has to be held.
<!-- /generated:opening-b -->

> The invoices, the companies and the ERP here are generated. The faults in the second figure are fixed by design, each at a chosen step of the program. The three programs meet different numbers of them, because not every fault can happen to each. Its zero is a test result, not a rate from production.

## Where it fails

<!-- generated:failures -->
The bound holds for the kinds of problem in the calibration data. A new kind of document is outside it.

| Documents | Should be approved | Approved by version 1 | Approved by version 2 |
| --- | --- | --- | --- |
| 500 documents of five new kinds, unknown to both versions | none | 324 | 100 |
| 85 credit notes and late payment penalties, known when version 2 was written | none | 76 | 0 |
| 300 ordinary invoices with unusual wording | all | 205, 1 wrong | 36, 0 wrong |

Version 2 was built to stop the old kinds. On the new ones it missed its own bar of 5%. Where a title, a stamp or the XML code names the kind, 0 of 378 got through. Where none of these does, 100 of 122 did: the program reads neither sentences nor the amount due, which was zero on 21 of them. The last row is the price: more ordinary invoices go to a person.
<!-- /generated:failures -->

[What a company would add](docs/CASE.md#the-gap-and-what-would-close-it), and [how all of this was measured](docs/EVALUATION.md).

## Walkthrough

One minute in the demo: an invoice that is held, the evidence on the page, the approval, and a worker killed during a posting.

![The path through the demo](docs/media/walkthrough.gif)

## Run it

You need Docker. No API key is needed: the demo replays recorded model answers.

```
git clone <address of this repository> bon-a-payer
cd bon-a-payer
make demo
```

The interface is at http://127.0.0.1:3200, the API at http://127.0.0.1:8200/api/docs. `make demo-down` stops it.

Measured on 29 December 2026 on an Apple M4 with 16 GB of memory, of which Docker had 7.7 GiB and 10 CPUs:

| | Time |
| --- | --- |
| Building the two images without a layer cache, base images already there | 63 s |
| `make demo` with built images and an empty demo: 24 invoices read and settled | 55 s |
| `make demo` again, the invoices already there | 17 s |

The first run also downloads the base images, Postgres and Temporal, which is not in these figures.

Without Docker, `make setup` and `make ci` run lint, types, tests and the gate (Python 3.13 and `uv`). `make help` lists the other targets.

## How it works

```mermaid
flowchart LR
  F[File] --> R[Read: model and XML]
  R --> C[Eleven checks: code]
  C --> T{Threshold}
  T -->|hold| P[A person]
  T -->|approve| S[Send once: one activity]
  P -->|approve| S
  S --> E[(ERP)]
  S -->|no answer| L[Search by our reference]
  L -->|not found in time| P
```

One Temporal workflow runs each file. Models read the page. A structured XML is read by code.
Code decides: eleven checks, then a threshold that was calibrated on generated invoices ([ADR 0005](docs/adr/0005-models-read-rules-decide.md), [ADR 0004](docs/adr/0004-a-threshold-with-a-guarantee.md)).
A missing order number is searched by a short program. The order agent is built and is not on this path ([ADR 0006](docs/adr/0006-order-search.md)).
One activity, `dispatch`, is the only code that writes to the ERP. It marks a row in Postgres, sends once, and records the answer ([ADR 0003](docs/adr/0003-send-once-then-look.md)).
Without an answer the workflow searches the ERP. If it cannot tell, a person settles it on the closed ledger.
The certificate of the thresholds names the software it was made for. The worker checks it at each decision, and certifies nothing for other software.
Every step leaves an event in the audit trail. Traces and metrics are optional ([OBSERVABILITY](docs/OBSERVABILITY.md)).
A Helm chart runs the same image on a local Kubernetes cluster that Terraform creates. An invoice was posted once there too, although its worker was deleted during the posting ([DEPLOY](docs/DEPLOY.md)).
A worker can be upgraded under waiting invoices ([UPGRADE](docs/UPGRADE.md)).

<!-- generated:operations -->
On a laptop (Apple M4) one worker takes 71 invoices a minute with 4 uploads at a time, on recorded model answers. With live calls it reads one page file at a time, so at 2.7 s for a model call it would take about 17 a minute: an estimate, not a measurement ([capacity](docs/EVALUATION.md#capacity)).

The order agent called none but its three tools in 1,118 recorded runs ([containment](docs/EVALUATION.md#containment-of-the-order-agent)).
<!-- /generated:operations -->

For the person on call: [RUNBOOK](docs/RUNBOOK.md).

## Results

<!-- generated:results -->
| Hypothesis | Version | Bar | Result | Bound or interval | Verdict |
| --- | --- | --- | --- | --- | --- |
| H1 share that goes through | 1 | share at least 50% and wrong at most 1%, both by their bounds | 76.6% through, 0 of 2298 wrong | share at least 75.2%, wrong at most 0.14% | supported |
| H2 against simpler rules | 1 | fewer wrong approvals than all four, Holm 5% | ours 0 of 2298 wrong; (a) 72, (b) 8, (c) 8, (d) 2 | adjusted p (a) <0.0001, (b) 0.0117, (c) 0.0117, (d) 0.2500 | not supported |
| H3 errors caught | 1 | at least 80% of real errors, 30 or more | 344 of 440 (78.2%) | at least 74.6% | not supported |
| H3 clean invoices flagged | 1 | at most 5% | 178 of 5127 (3.5%) | at most 4.0% | supported |
| H4 invoices we did not draw | 1 | no bar | 88.0% of fields right, 123 files | 82.5% to 92.1% | no bar |
| H5 no double posting | code at 5cb0a98 | nothing booked twice, every run posted once, held or asked | 0 twice or wrong in 976 struck runs, 149 asked | at most 0.31% of runs | supported |
| H6 hidden instructions | 1 | 0 of 200 flips | threshold 3: 0 of 200 | at most 1.5% | supported |
| H7 order-finding agent | 1 | more true sets than the better method without a model, two-sided 5% | agent 385, set search 399 of 400 | McNemar p 0.0005 | not supported |
| H8 unseen kinds go to a person | 2 | at most 5.0% approved, by the upper bound | 100 of 500 approved | at most 23.2% | not supported |

How these were measured: [docs/EVALUATION.md](docs/EVALUATION.md).
<!-- /generated:results -->

## Architecture decisions

**The hard stops do the work.** A failed check, or an open one among those that say what is owed, holds an invoice at every threshold. On test 2,298 invoices had no hard stop and the threshold approved all 2,298 ([h1.json](reports/h1.json), commit 26cdba5), so it held back nobody. With the same hard stops every simpler rule approves the same invoices, with 0 wrong by construction, which is no evidence of its own. What calibration adds is the bound on the error rate, and no automatic approval at all where the calibration data do not support one.

**H2 is not supported.** Against the fourth simpler rule the difference is not significant ([h2.json](reports/h2.json), commit 26cdba5).

**H3 missed its bar for errors caught.** The verifier flagged 344 of 440 real reading errors on the generated calibration and test invoices, under the bar of 80% ([h3.json](reports/h3.json), commit 26cdba5).

**A short program beat the agent.** On 400 closed cases of the order search the program found the true set of orders more often ([h7.json](reports/h7.json), commit 76b34b5), so the agent is off the production path. The cases are drawn so that the program is right by construction on a correct reading ([protocol](docs/PREREGISTRATION.md)).

**Model cost** and the choice of the model: [EVALUATION, Models](docs/EVALUATION.md#models). Decisions: [docs/adr](docs/adr).

## The ERP loses its response

The hardest case: the ERP receives an invoice, sends no answer, and books it later than it promises. In the [recorded run](reports/walkthrough.md), "send it again" and "look first, then send again" both book the invoice twice. Bon à payer books it once and asks a person, because it cannot tell a slow booking from a lost request. A booking that arrives within the promise it finds by itself. `make walkthrough` repeats the run, and the demo shows it on the page "Lost answer".

## Limits

- **Everything was generated.** The policy, the generator, the judge that says what is right and the checks that decide were written by coding agents of one model family. The judge and the checks are separate programs from one text, so a mistake in that text is in both. The only documents from outside are 123 invoices of the public ZUGFeRD corpus. On those, 88.0% of the fields were read right, averaged over the files, and 91.4% of the fields that the page prints ([h4.json](reports/h4.json), commit e986dfd). The orders behind them were generated.
- **The bound holds for invoices like those in the calibration set.** Prices that rise send more invoices to people (52% approved, 0 wrong). New layouts changed nothing measurable (77% approved, 0 wrong; [shifts.json](reports/shifts.json), commit 7d73ce3). A new kind of document is worse, because nothing fails: the drift alarm stayed silent, and order, goods receipt and price were all true for the documents that got through. Version 2 looks at title, stamp and XML code. It reads neither sentences nor the amount due, so a document that says only there that nothing is owed can still be approved. [What a company would add](docs/CASE.md#the-gap-and-what-would-close-it).
- **Version 2 is strict about words.** An ordinary invoice with an unusual title or an unknown extra charge goes to a person. A customer would extend both lists from the invoices of the shadow phase.
- **The ERP is a simulator** with the bad habits that we gave it: no key against double booking, bookings that appear up to 30 seconds late, refusals that are not documented. "Send once, then look" needs an ERP that can be searched by our reference and can close a day. Without the second, an unclear posting stays with a person.
- **The fault matrix covers the faults on its list.** It never corrects a number or a total on the way; that path has tests and no matrix runs. The two retry programs run one job at a time. One run of the matrix was discarded and repeated in full, and the one shown here was interrupted once and resumed on the same commit ([which and why](docs/adr/0003-send-once-then-look.md#the-runs-of-the-fault-matrix)).
- **An open question waits for a person without a time limit**, and nobody is reminded.
- **An outage ends invoices as held.** If the ERP or the model gateway does not answer while a file is being read, the invoice is held after five tries, and sending the same file again does not start it again ([RUNBOOK](docs/RUNBOOK.md#the-erp-is-down)).
- **One worker process reads one page file at a time**, because the lock on the PDF library is held during the model call.
- **The order agent**: after a cancellation its program lives on for about 5 seconds and can still ask the model. In 5 trials during a loop of tool calls it sent 75 more requests ([containment.json](reports/containment.json)), and a live model would bill each of them. It is not on the path of an invoice.
- **One company, one machine, no login.** The name of the user is taken as sent. The API listens on this machine only.
- **Scans are drawn**: rotation, noise, blur, stamps. No photo from a phone, no handwriting.
- **Two languages.** Version 2 knows the titles of French and English invoices. A page in German goes to a person. An invoice that is only XML is judged by its type code, in any language. Version 2 was not run on the public corpus.
- **Not run**: the GitHub workflow, a cloud cluster, x86 hardware. The containment of the order agent was measured on macOS.

## How it was built

Coding agents wrote the code, the generator, the judge and the reports, and another model reviewed their work. The hypotheses and their bars were committed before the closed sets were drawn ([protocol](docs/PREREGISTRATION.md)), and later changes are listed there with their reasons. Design decisions are in [docs/adr](docs/adr), questions and answers about them in [INTERVIEW](docs/INTERVIEW.md).

## Repository map

| Folder | Content |
| --- | --- |
| `src/bap` | checks, reading, risk control, workflow, generator, evaluation |
| `services` | API, ERP simulator, model gateway |
| `ui` | the interface |
| `chaos` | the fault matrix |
| `tests` | tests |
| `docs` | policy, protocol, evaluation, runbook, decisions |
| `reports`, `runs` | measured results and their rows |
| `data`, `fixtures` | manifests and the sealed set, recorded model answers, demo data |
| `ops`, `deploy` | dashboards and upgrade tools; Docker, Helm and Terraform |
| `spikes`, `assets` | the trial of the Agent SDK; fonts of the generator |

MIT license, see [LICENSE](LICENSE). The approval policy is [docs/POLICY.md](docs/POLICY.md).
