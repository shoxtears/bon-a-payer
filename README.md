# Bon à payer: supplier invoices checked and booked once

<!-- generated:hero -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/media/hero-dark.png">
  <img src="docs/media/hero-light.png" alt="One square per test run with a fault. Bon à payer: 976 runs, 0 booked twice, 319 left to a person. A plain retry: 826 runs, 266 booked twice, 38 left to a person. Search first, then send again: 1,050 runs, 131 booked twice, 56 left to a person. All others were booked once.">
</picture>
<!-- /generated:hero -->

When an accounting system (the ERP) stops answering in the middle of a booking, a plain retry sends the invoice again, and it can be booked twice. Bon à payer reads supplier invoices, checks them against orders and deliveries, books the clear ones, and asks a person when it cannot be sure.

<!-- generated:booked-twice -->
**0 of 976 test runs with an injected fault booked an invoice twice.** The faults: lost answers, killed workers, late bookings, repeated deliveries, refusals, a second invoice for the same goods.

| When no answer comes, the program | Booked twice |
| --- | --- |
| **Bon à payer**: never sends again by itself. It searches, and asks a person if it cannot tell | **0 of 976** |
| sends again | 266 of 826 (32%) |
| searches the ERP, then sends again | 131 of 1,050 (12%) |
| waits out the ERP's promised delay, searches, then sends again (added later) | not run yet |

The price: 319 of the 976 runs (33%) ended with a person. The ERP is a simulator, the invoices are generated, the faults were picked by hand and the waiting times are shortened. These are test results, not rates from production ([method](docs/EVALUATION.md#h5-no-double-posting)).
<!-- /generated:booked-twice -->

![The demo after a worker was killed](docs/media/walkthrough.gif)

A worker is killed right after it sent an invoice. The next one searches the ERP and finds one booking ([the whole minute](docs/media/walkthrough.mp4)).

<!-- generated:booked-twice-chart -->
![Booked twice under injected faults: Bon à payer 0 of 976](docs/media/booked_twice.svg)
<!-- /generated:booked-twice-chart -->

## What I learned

<!-- generated:learned -->
- **A short program beat the AI agent.** On 400 invoices with a missing or wrong order number the program gave the right answer 399 times, the agent 385 times. The program ships, the agent is switched off.
- **The model reads, code decides.** Eleven checks in code decide, and each says why in one sentence.
- **A check only stops what it looks for.** I rebuilt the check on the kind of document after a failed test. It still let 100 of 500 documents of unseen kinds through.
- **The calibrated threshold added no accuracy.** Simpler rules with the same fixed checks approved nothing wrongly either. The threshold adds a bound on the error rate, not accuracy.
<!-- /generated:learned -->

## How accurate it is

<!-- generated:accuracy -->
On 3,000 generated invoices of familiar kinds it approved 74.6% without a person, none of them wrongly. That is a second look: the results of the first version on the same invoices were known when this one was written ([the first version's registered result](docs/EVALUATION.md#h1-half-of-the-invoices-go-through-alone-version-1)). On unfamiliar ones it is much weaker: it wrongly approved 100 of 500 documents of unseen kinds, such as goods sent free of charge, and approved only 36 of 300 good invoices with unusual wording. A real company would start in shadow mode: the program decides, people book, and every difference is looked at.
<!-- /generated:accuracy -->

## Known failures

- **Text that takes the claim back.** The program reads neither sentences nor the amount due, so "these goods are free" gets through.
- **Bars it missed.** It did not beat all four simpler rules, caught too few wrong readings, and let too many unseen kinds through ([all results](docs/EVALUATION.md#results)).
- **A long outage.** After five tries an invoice stays held, and sending the file again does not restart it.
- **No login**, and one company only.

[All limits](docs/LIMITS.md), and [what a company would add](docs/CASE.md#the-gap-and-what-would-close-it).

## Run it

You need Docker. No API key: the demo replays recorded model answers.

```
git clone https://github.com/shoxtears/bon-a-payer
cd bon-a-payer
make demo
```

Open http://127.0.0.1:3200. On the page Reconciliation you can kill the worker yourself. `make demo-down` stops the demo.

Without Docker: `make setup` and `make ci` (Python 3.13, `uv`).

## How it works

```mermaid
flowchart LR
  F[File] --> R[Read: model and XML]
  R --> C[Eleven checks: code]
  C -->|clear| S[Send once]
  C -->|unclear| P[A person]
  P -->|approves| S
  S --> E[(ERP)]
  S -->|no answer| L[Search by our reference]
  L -->|not found in time| P
```

Each file is one Temporal workflow, so it survives crashes and releases. Before a request leaves, one row in Postgres marks it as sent, and only the run that made the mark may send ([ADR 0003](docs/adr/0003-send-once-then-look.md)). All model calls pass a gateway that holds the key and stops at a spending cap. Every step is written to an audit trail.

A Helm chart runs it on a local Kubernetes cluster ([DEPLOY](docs/DEPLOY.md)).

## How it was built

Coding agents wrote the code, the generator, the judge and the reports; another model reviewed them. I set the problem and the limits, and approved the plan with its bars. The bars were committed before the test data existed ([protocol](docs/PREREGISTRATION.md)). The results above are generated from committed runs, and CI computes them again.

## Read on

The customer and the rollout: [CASE](docs/CASE.md). Every result: [EVALUATION](docs/EVALUATION.md). Why it is built so: [decisions](docs/adr). When an invoice may be approved: [POLICY](docs/POLICY.md). For the person on call: [RUNBOOK](docs/RUNBOOK.md), [OBSERVABILITY](docs/OBSERVABILITY.md), [UPGRADE](docs/UPGRADE.md).

[MIT license](LICENSE).
