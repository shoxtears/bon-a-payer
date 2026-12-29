# 0004. The approval threshold comes from Learn then Test

Date: 2026-12-27. Status: accepted.

## Context

"The system approves by itself when it is confident" raises the next question: how often is it wrong
then? A threshold picked where past data shows few errors has no answer, because the same data chose
it and judged it.

## Options

1. **A threshold chosen by eye** on past data, with the error rate seen there.
2. **The confidence that a model states.** It is compared as a baseline. Nothing ties the number to
   an error rate.
3. **Conformal risk control.** Bounds the risk on average over calibration sets, for losses that only
   go down as the rule gets stricter. The share of errors *among approved* invoices is not such a loss.
4. **Learn then Test** (Angelopoulos and others, arXiv 2110.01052). Tests thresholds one after the
   other with exact binomial p-values. It holds with a stated probability for the threshold that is
   returned, and it may return none.

## Decision

Option 4. The score of an invoice is the number of checks that could not be decided. Two things hold
an invoice before the score is looked at: a failed check, and an undecided one among the seven that say
what we owe (kind of document, orders, receipt, quantity, price, tax, duplicate). The bound describes invoices like
those of the sample. It says nothing about a supplier who leaves out a quantity on purpose, so that
case is closed by a rule and not by the threshold. What the dial decides is how much may stay open
about the bank account, the supplier's identifiers, the place of a value on the page, and the match of
page and XML.

There are three stops: at most 1%, 2% or 5% wrong approvals, with error budgets of 0.03, 0.01 and
0.01. Together they hold with 95% confidence, so the customer can move between them. Values in
between are not offered, because nothing was tested for them.

A wrong approval is an invoice that the policy holds, or one that is posted against the wrong orders
or with a wrong value.

## Consequences

- The bound holds for invoices like those of the calibration set. New layouts, a price increase or a
  new kind of fraud are outside it. The shift sets measure what happens then, and the drift alarm
  tells when the checks start to answer differently.
- It needs volume. At 1,500 approvals the 1% stop tolerates 7 errors. A system that is wrong in 0.3%
  of its approvals passes in 91% of all calibrations, one that is wrong in 0.5% only in 52%.
- It needs labels: a sample of approved invoices has to be checked by a person, also later on.
- "None" is a possible result, and the interface shows it as such.

## What the measurements showed

- Calibration certified threshold 3 at all three stops, for version 1
  ([calibration.json](../../reports/calibration.json), commit 80528f4) and for version 2, where it
  is a second look at the same invoices ([v2/calibration.json](../../reports/v2/calibration.json),
  commit b0411dc).
- On the 3,000 generated test invoices, 2,298 had no hard stop and the threshold approved all
  2,298 ([h1.json](../../reports/h1.json) and its rows in `runs/test.jsonl.gz`). The hard stops did
  the work. The threshold adds the bound, and approves nothing where calibration does not support it.
- The drift alarm is part of the evaluation. The running system computes none.
