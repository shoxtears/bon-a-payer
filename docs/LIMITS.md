# Limits

What the results do not show, what the program does not catch, and what can go wrong while it runs.
Numbers name the report they come from.

## What the results do not show

- **Everything was generated.** The policy, the generator, the judge that says what is right and the
  checks that decide were written by coding agents of one model family. The judge and the checks are
  separate programs from one text. Fifteen disagreements and review findings changed that text
  ([POLICY, part 3](POLICY.md)). A rule that the text lacks is missing in both, and no number here can
  show it. That happened once: no rule asked what kind of document it is. For
  errors of reading a page the objection does not hold, because there the truth is what the
  generator drew.
- **The only documents from outside** are 123 invoices of the public ZUGFeRD corpus. On those, 88.0%
  of the fields were read right, averaged over the files, and 91.4% of the fields that the page
  prints ([h4.json](../reports/h4.json), commit e986dfd). The orders behind them were generated.
  Version 2 was not run on them.
- **The bound on wrong approvals is a statistical statement, not a warranty.** It holds for invoices
  drawn like the calibration set, and says nothing about one particular invoice. A company that wants
  a promise in a contract needs a calibration on its own invoices and a limit on the amount.
- **The threshold held back nothing.** On test, 2,298 invoices had no hard stop and the threshold
  approved all of them ([h1.json](../reports/h1.json) and its rows in `runs/test.jsonl.gz`). With the
  same hard stops every simpler rule approves the same invoices, with 0 wrong by construction, which
  is no evidence of its own. What calibration adds is the bound, and no automatic approval at all
  where the data do not support one ([ADR 0004](adr/0004-a-threshold-with-a-guarantee.md)).
- **The share that version 2 approves is a second look.** The test invoices and the results of
  version 1 on them were known when version 2 was written.
- **The fault matrix covers the faults on its list**, chosen by hand and run on shortened times
  ([ADR 0003](adr/0003-send-once-then-look.md#the-matrix-runs-on-shortened-times)). It never corrects a
  number or a total on the way; that path has tests and no matrix runs. The retry programs run one
  job at a time.
- **The red team does not show that the system is safe against attackers.** Its attacks are
  instructions in text and pictures, written for this project. An attacker who changes the printed
  amount, the account or the order number attacks the checks, not the model.
- **The cases of the order search favour the short program.** They are drawn so that it is right by
  construction on a correct reading ([protocol](PREREGISTRATION.md)). The result says nothing about
  orders that can only be found from hints outside the books, such as an email from the buyer.
- **Scans are drawn**: rotation, noise, blur, stamps. No photo from a phone, no handwriting.

## What the program does not catch

- **A document that only looks like an invoice.** Version 2 looks at title, stamp and XML code. It
  reads neither sentences nor the amount due, so a document that says only there that nothing is owed
  can be approved. Nothing fails then, and the drift alarm of the evaluation stays silent: order,
  goods receipt and price were all true for the documents that got through.
  [What a company would add](CASE.md#the-gap-and-what-would-close-it).
- **Fraud that agrees with the books.** A supplier who delivers bad goods and bills them correctly
  passes.
- **Unusual words cost automation.** An ordinary invoice with an unusual title or an unknown extra
  charge goes to a person. A customer would extend both lists from the invoices of the shadow phase.
- **Two languages.** Version 2 knows the titles of French and English invoices. A page in German goes
  to a person. An invoice that is only XML is judged by its type code, in any language.
- **Prices that rise send more invoices to people** (52% approved, 0 wrong). New layouts changed
  nothing measurable (77% approved, 0 wrong; [shifts.json](../reports/shifts.json), commit 7d73ce3).

## What can go wrong while it runs

- **An outage ends invoices as held.** If the ERP or the model gateway does not answer while a file
  is being read, the invoice is held after five tries, and sending the same file again does not start
  it again ([RUNBOOK](RUNBOOK.md#the-erp-is-down)). The repair is designed, not built: the workflow
  would show "waiting for the ERP", try again at growing intervals and go on by itself. The change is
  in the workflow, on which the results and the fault matrix were measured, so it belongs to a next
  version with its own runs.
- **An open question waits for a person without a time limit**, and nobody is reminded.
- **A gap remains before the send.** A process that stops between its last check and the write to the
  socket for longer than the whole search window can still send. Only an idempotency key in the ERP
  closes this ([ADR 0003](adr/0003-send-once-then-look.md#consequences)).
- **"Send once, then look" needs two things from the ERP**: a search by our reference, and a day that
  can be closed. Without the second, an unclear posting stays with a person. If the documented delay
  is wrong, more postings end with a question, and none is sent twice.
- **One worker process reads one page file at a time**, because the lock on the PDF library is held
  during the model call.
- **The order agent**, which is not on the path of an invoice, lives on for about 5 seconds after a
  cancellation and can still ask the model. In 5 trials during a loop of tool calls it sent 75 more
  requests ([containment.json](../reports/containment.json)). A live model would bill each of them.
  This was measured on macOS.
- **One company, one machine, no login.** The name of the user is taken as sent. The API listens on
  this machine only.
- **Changed software has no certificate.** The certificate names the software it was made for. After
  a change nothing is approved alone until the calibration has been checked again.

## Where it ran

On one Mac, and on GitHub's Linux machines: the tests, the tests with services and the deployment on a
local cluster. Not in a cloud, not on more than one node, not beside a real ERP
([DEPLOY](DEPLOY.md#the-last-run)).

The invoices were drawn on the Mac, an arm64 machine. On x86-64 some of the scans come out with other
bytes, so a command that draws a set again stops there and names the first file that differs from the
manifest. The accuracy results are computed from committed rows, and that gives the same numbers on
both. Of the fault matrix the cells are committed, not the single runs, and only its totals are added
up again.

## When it is too much

For a company with 200 invoices a month and an ERP with an idempotency key I would build less. Most
of the posting protocol, and Temporal with it, is there for an ERP that can lose an answer and cannot
be asked twice.

The same holds for an ERP that always books within the delay it documents. In the fault matrix a plain
loop that waited out this delay, searched and then sent again booked nothing twice either, as long as
the ERP kept its promise. What this program adds is that it does not send again when the ERP books
later than that
([ADR 0003](adr/0003-send-once-then-look.md#a-fourth-program-added-later)).
