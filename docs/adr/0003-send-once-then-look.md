# 0003. Send once, then look; never send again without the closed ledger

Date: 2026-12-27. Status: accepted.

## Context

The ERP has no idempotency key and books the same invoice twice if it is asked twice. A response can
get lost after the booking, and a booking can appear up to 30 seconds after its response was lost.
So an empty search has two meanings: the request never arrived, or the booking is still coming.
Nothing on our side can tell the two apart.

## Options

1. **Retry with backoff.** The usual reflex. It books twice whenever the response was lost after the
   booking.
2. **Search first, then retry.** Better, and still wrong for a late booking.
3. **Send once and treat every doubt as unknown.** Some invoices end with a question to a person.

## Decision

Option 3.

- The business key (supplier, normalised invoice number, currency, total) is unique in the database,
  across all workflows.
- `READY -> DISPATCHED` is one SQL statement, committed before the request leaves. Only the execution
  that made this change sends, and it sends once.
- After that there are two ways out: the answer of the ERP, or a search by our reference. Found once
  with the same content: `CONFIRMED`. Not found after the documented delay and a margin:
  `UNRESOLVED`, and a person sees it.
- A person can release the invoice for a new attempt only with a ledger day that the ERP has closed.
  Closing books everything the ERP had accepted, so a closed day without our reference is an answer.
  An open day is refused.
- A dispatch that stalled between the mark and the send does not send any more once its deadline has
  passed. Directly before the send it reads the row again: still `DISPATCHED`, still this attempt,
  and younger than the deadline by the clock of the database. The process clock is checked too.
- **Look, then reserve if nothing has changed.** `prepare` reads the ERP once, with no lock held.
  Then it reads our other rows of the supplier (`READY`, `DISPATCHED`, `UNRESOLVED`, `CONFIRMED`,
  `DISCREPANT`) with the supplier's revision, runs the eleven checks on both, and writes the `READY`
  row in one short transaction only if the revision has not moved. A reservation is written only
  for what is dispatched next. The reason: a rule that reserved first and then moved its own row
  let three invoices share two units. A took order 1, B moved from order 1 to order 2, and C had
  read B on order 1 in between. A lock held over the ERP reads would also work, and was not taken:
  one slow ERP answer would stop every invoice of the supplier.
- **Our rows that the ERP shows are known by the order of the reads.** `prepare` notes which rows
  are `CONFIRMED`, then reads the ERP, which shows those. A `DISCREPANT` row is added as well: the
  entry a person accepted differs from our request and may not show its quantities, so the next
  invoice for them asks a person. Every other row that may
  hold goods is added to the books, also one that is confirmed meanwhile: counted twice for a
  moment, it only asks a person. A row is never recognised in the ERP by its number and total,
  because another invoice can have both.
- **The rows of this workflow are read by its id too.** The business key comes from values read
  from the document, and a corrected number, total or supplier changes it. If the file is already
  in the ledger under another key, it is refused and the refusal names the number and the entry.
  A reservation that an earlier run gave up under another key is shown to a person first.
- **A workflow never reserves while another row of it may be in the ledger.** `reserve` checks
  this in its own transaction, after it has made the workflow's other `READY` rows `VOID`, so a
  late dispatch of an earlier run either shows its mark or finds nothing to send. A posting under
  another key that is in flight is taken over and followed like one of our own. If the ledger
  releases it, a person is asked about the corrected number before that is sent.
- A billed quantity that the request does not hold goes to a person, with one sentence for each.
  Nothing incomplete is sent without that approval. A line whose unit price was not read is
  always such a sentence, with the price derived from its net amount.
- A dispatch names the hash of the request that was checked. A row that holds something else is
  not sent.
- **`VOID` is a reservation that was never sent.** A dispatch that did not happen, a failed
  `prepare`, a rejection, a cancellation and a corrected number or total all end in `VOID`. It
  holds no goods and keeps the business key. The same run may reserve again. Another run or
  workflow asks a person first, so a rejected invoice never posts by itself when delivered again.
  Nothing expires by age. A person's rejection is remembered in the same way when nothing was
  reserved: a `VOID` row without lines, for the key as read and as corrected. The same invoice in
  another file then asks a person. Every workflow releases what it has not sent when it ends,
  also after it posted.
- Two ways lead to a `READY` row that nobody will send: an operator terminates a workflow
  between `prepare` and the dispatch, or an execution of `prepare` that Temporal has given up on
  wakes up after the workflow has ended. The sweeper of the API makes such a row `VOID` when
  Temporal says that its workflow has ended or does not exist, with the attempt it saw. A run
  that has reserved the row meanwhile has raised the attempt and keeps it. A sweeper that cannot
  ask Temporal changes nothing. It never touches another state and never sends.
- Limit: a workflow that an operator terminates during a dispatch leaves a posting that nobody
  is asked about until a new run adopts it. This cannot lead to a second posting.
- Only a documented refusal code (`services/erp/README.md`) makes a posting `REJECTED`, and only
  a person reopens it. Every other answer leaves the outcome unknown until the search or the
  ledger settles it.
- A discrepancy is not a success. If a person names one of several entries, or one that differs
  from what was sent, the posting and the invoice end `DISCREPANT`.
- A search and the ledger are compared with every field the ERP returns: supplier, invoice number,
  issue date, order numbers, the three totals with their currency, and the billed lines.
- A new run of the same workflow only follows a posting that an earlier run left in flight. A
  cancelled workflow whose posting may be in flight follows it to the end, a person's answer from
  the ledger included: while it is unresolved the workflow keeps running and takes the answer.
  Then it frees what was not sent and ends as cancelled. A cancellation never leaves a posting
  that nobody is asked about.
- Every wait for a person is preceded by an `asked` event with the question number (the attempt for
  the ledger). The answer event names the same number, and an answer to another question is refused.

## Consequences

- The price is the number of unresolved invoices. It is reported next to the number of duplicates.
- What remains: a process or machine that stops between the last deadline check and the write to the
  socket for longer than the whole window, or an ERP that leaves a received request unread past the
  end of the day. The same holds for another system or a person who books the same goods between our
  look and our send: the look covers our own rows and what the ERP shows. Only an idempotency key
  in the ERP removes this. If a customer's ERP offers one, use it and delete most of this protocol.
- The documented delay is an input. With a wrong value more invoices end unresolved; it does not lead
  to a second posting, because nothing is sent again by itself.

## The runs of the fault matrix

The whole matrix was started four times. All four reports are in the repository. The pages show the
last one.

| Started | Commit | State | Report |
|---|---|---|---|
| 2026-12-27 | b9e687a | complete, replaced: a review found that 162 of its 2,862 runs never met their fault | [runs/matrix/2026-12-27-b9e687a.json.gz](../../runs/matrix/2026-12-27-b9e687a.json.gz) |
| 2026-12-27 | ac3b85c | complete, replaced: worker, checks and page reading changed after it | [runs/matrix/2026-12-27-ac3b85c.json.gz](../../runs/matrix/2026-12-27-ac3b85c.json.gz) |
| 2026-12-28, 23:47 | 0bb770f | complete, **discarded** | [runs/matrix/2026-12-28-0bb770f-discarded.json.gz](../../runs/matrix/2026-12-28-0bb770f-discarded.json.gz) |
| 2026-12-29, 00:33 | 5cb0a98 | complete. Stopped at 00:57 after 1,828 of 2,852 runs, because the machine lost its power supply, and resumed at 03:41 on the same commit | [reports/fault_matrix.json](../../reports/fault_matrix.json) |

**Why the third run was discarded.** Version 2 of the checks wants an electronic invoice to say what
kind of document it is (type code 380 for an ordinary invoice). The XML invoices of the test
harness did not say it. So the program held every invoice in the cells with a rival invoice, no
posting started there, and the planned fault never struck: in 104 runs of this program, 64 of the
naive retry and 88 of search then retry. Nothing had been booked twice by this program in that run
either, but a fault that never strikes shows nothing. The repair is one line in
`chaos/invoices.py` with a test that fails without it. No code of the product was changed for it,
and the whole matrix was run again, not only those cells.

**The 8 runs that got stuck in the third, discarded run.** They belong to the cells in which an
operator takes over a posting that is in flight. The records show the invoice held and a question to
a person open. The person that the harness plays waits for the posting to start before it answers
anything, and no posting could start, so the harness gave up after 240 seconds. In the other 232
rival runs the same person answered the same kind of question, and every workflow ended. An invoice
with an open question does wait without a time limit, in the real system too. It stands on the
Exceptions page, the dashboard shows the age of the oldest one, and nobody is reminded. In the
fourth run none got stuck.

**The fourth run is older than the last repair.** After it, one method of `src/bap/workflow/worker.py`
was repaired: a reading that is cancelled ends at once, so that a worker can stop while a model call
hangs. So the hash of the software that was tested is not the hash of the software in this
repository. Of the files behind that hash, only `worker.py` differs. The matrix never runs the
repaired method, because its worker takes recorded readings (`chaos/steps.py`) and opens no PDF. The
posting code, the ERP client and the SQL are the same, and the matrix was not run again.

**What was repeated inside the fourth run.** Eleven of the 2,852 runs were started twice. Eight runs of
search then retry were under way when the matrix was stopped. Two runs of this program were repeated
because Temporal did not answer the harness. In one run of this program the fault had not struck: the
invoice was posted once, and the harness repeats such a run. The report lists these attempts. A run
that ends badly is never repeated: the first bad result of a run is the one that counts.

## The matrix runs on shortened times

A run with the real times would wait for up to a minute, thousands of times. So the harness
(`chaos/settings.py`) shortens them for all programs alike:

| | In the matrix | In the program |
|---|---|---|
| The ERP says that a late booking appears within | 2 s | 30 s |
| Margin on top | 4 s | 30 s |
| So the search goes on for | 6 s | 60 s |
| Time between two searches | 0.6 s | 5 s |
| Wait for the ERP's answer | 1.5 s | 10 s |
| A marked posting may still leave within | 2.5 s | 5 s |
| Temporal notices a killed worker after | 10 s | 10 s |

The plain loops try three times more, after 0.5, 1 and 2 seconds. A booking that comes later than the
ERP says comes after 8 to 10 seconds, so after our search has given up. When the worker is killed as
well, Temporal goes on only after its 10 seconds, which are not shortened. In all 30 such runs the
last search then found the booking.

The order of the events is that of the program. The ratios are not: the search goes on for three
times the ERP's limit in the matrix and for twice the limit in the program. No run of the matrix used
the real times.

## A fourth program, added later

A review asked why no plain program waits. The ERP documents how late a booking can appear, so a
loop can wait that long, search, and only then send again. After an empty search it would know that
the request never arrived. So a fourth program was added when the result of the other three was known.
It is the loop that searches first (`chaos/naive.py`) with a wait of the full documented delay before
each search, also after a restart. It waits without the margin that Bon à payer adds. It ran on
2026-12-29 at commit 69f22d6, with the same cells, faults and repetitions: 1,044 runs, and in every
one the fault struck ([reports/fault_matrix_waiting.json](../../reports/fault_matrix_waiting.json)).
The other programs were not run again.

| | Runs | Booked twice | Booked once | Held | Asked a person |
|---|---|---|---|---|---|
| looks first, then sends again | 1,050 | 131 | 863 | 56 | 0 |
| waits, looks, then sends again | 1,044 | 58 | 930 | 56 | 0 |
| Bon à payer | 976 | 0 | 657 | 170 | 149 |

"Booked once" holds two runs of each loop in which the invoice is in the ledger once and the
loop's own records do not say so.

**What it shows.** All 58 doubles are in one column, the ERP that books later than it promises, and
there every run of this loop booked twice. Everywhere else it booked nothing twice. So if the promise
always holds, this simple loop is enough against double bookings, and it leaves less to people: a
request that never arrived it sends again by itself, while Bon à payer asks. The difference is what
happens when the promise is broken. The loop takes an empty search as permission to send. Bon à payer
never does.

**Bon à payer in that column.** It booked nothing twice in 34 runs. In the 4 runs without a kill it
asked a person each time. In the other 30 the worker was killed as well, the last search came after
the booking, and the invoice was booked once with no question. That part comes from the shortened
times. With the real ones the search lasts 60 seconds. A booking that comes after the last search
would lead to a question. No run measured this.

**What it does not show.** The late bookings were set to come after 8 to 10 seconds, later than either
program looks when no worker is killed. So a double in every run follows from the design. A loop that waited longer could find
some of these bookings. This was not measured: a longer wait moves the limit and does not remove it.
The share of 58 in 1,044 follows from the number of such cells and says nothing about how often an
ERP is late.

One pair cell is left out for this loop: a fault between two searches when the booking comes late but
in time. After the wait its first search finds the booking, so there is no second one. In the single
cells of the same point the request gets lost instead, for the same reason.

## The hardest case, step by step

The ERP receives an invoice, sends no answer, and books it later than it promises. In the
[recorded run](../../reports/walkthrough.md) "send it again" and "look first, then send again" both
book the invoice twice. This program books it once and asks a person, because it cannot tell a slow
booking from a lost request. A booking that arrives within the promise it finds by itself.
`make walkthrough` repeats the run, and the demo shows it on the page "Lost answer".
