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
- **Reserve first, then look.** Before every dispatch, `prepare` writes our `READY` row, then reads
  our other rows of the supplier (`READY`, `DISPATCHED`, `UNRESOLVED`, `CONFIRMED`), then the ERP,
  and runs the ten checks again with those rows added as registered invoices. Of two invoices that
  arrive together at least one sees the other, without a lock and without a rule for who wins. A
  check that got worse than the one the decision or the person saw stops the send and goes to a
  person. A row that a person rejected stays `READY` and counts too.
- The dispatch names the hash of the request that was checked. A row that holds something else is
  not sent.
- A search and the ledger are compared with every field the ERP returns: supplier, invoice number,
  issue date, order numbers, the three totals with their currency, and the billed lines.
- A new run of the same workflow only follows a posting that an earlier run left in flight. A
  cancellation waits until a posting in flight is `CONFIRMED`, `REJECTED` or `UNRESOLVED`.
- Every wait for a person is preceded by an `asked` event with the question number (the attempt for
  the ledger). The answer event names the same number, and an answer to another question is refused.

## Consequences

- The price is the number of unresolved invoices. It is reported next to the number of duplicates.
- What remains: a process or machine that stops between the last deadline check and the write to the
  socket for longer than the whole window, or an ERP that leaves a received request unread past the
  end of the day. The same holds for another system or a person who books the same goods between our
  look and our send: the look covers our own rows and what the ERP shows. Only an idempotency key in the ERP removes this. If a customer's ERP offers one, use it and
  delete most of this protocol.
- The documented delay is an input. With a wrong value more invoices end unresolved; it does not lead
  to a second posting, because nothing is sent again by itself.
