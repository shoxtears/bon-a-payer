# 0005. Models read, rules decide

Date: 2026-12-27. Status: accepted.

## Context

A model can be given the policy, the orders and the invoice and be asked whether to approve. That is
the shortest way to a demo.

## Decision

Models are used where the input has no fixed form: reading a page. Everything that follows is code:
three-way match, tax arithmetic, duplicate search, threshold. A model was also tried for proposing
orders for an invoice that names none; a short program does that now (record 0006).

- A model returns values as they are printed. Code converts them, and a value that cannot be found
  again on the page is dropped.
- A model never sees the decision and has no tool that writes. A proposal of orders, from the program
  or the agent, goes through the same checks as orders printed on the invoice.
- When a value is not read, the check that needs it says "missing". It does not fail, and it does not
  pass.

## Consequences

- Each decision can be explained to an accountant with one sentence per check, and it is the same
  tomorrow.
- A hidden instruction on an invoice can at most change what is read. It then has to survive the
  checks. The red team measures how far that goes.
- The policy has to be written down exactly. Its corrections are listed in `docs/POLICY.md`, part 3:
  disagreements of two independent programs and findings of reviews, and one finding of a closed
  set, the missing check on the kind of document.
- "The model decides" is one of the baselines, so whether this choice pays off is measured.
- A check that reads no sentences cannot tell what a sentence says. That is where version 2 lets
  documents of unknown kinds through ([EVALUATION](../EVALUATION.md)).
