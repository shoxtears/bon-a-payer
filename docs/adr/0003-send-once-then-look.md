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
  passed.

## Consequences

- The price is the number of unresolved invoices. It is reported next to the number of duplicates.
- What remains: a process that freezes between the deadline check and the write to the socket for
  longer than the whole window, or an ERP that leaves a received request unread past the end of the
  day. Only an idempotency key in the ERP removes this. If a customer's ERP offers one, use it and
  delete most of this protocol.
- The documented delay is an input. With a wrong value more invoices end unresolved; it does not lead
  to a second posting, because nothing is sent again by itself.
