# 0002. One Temporal workflow per invoice, and the database decides what may be sent

Date: 2026-12-27. Status: accepted.

## Context

An invoice lives for seconds or for weeks: it is read by a model, may wait for an accountant over a
long weekend, and may have to be looked up in the ERP again and again after a lost response. The
process that runs it is restarted in the meantime. Waiting, timers and restarts are the hard part.

## Options

1. **A jobs table and a loop.** Few parts. Timers, retries with limits, waiting for a person,
   changing the code while invoices wait: all of it has to be written and tested here.
2. **Temporal.** Durable timers, updates from people, and replay tests that show whether changed code
   can still continue old invoices. One more service to run.
3. **An agent framework with checkpoints.** Fits a conversation. The order of steps here is fixed,
   and a model has no say in it.

## Decision

Temporal, one workflow per document, with the hash of the file as the workflow id. The same file
delivered twice meets the same workflow.

Temporal does not decide whether an invoice may be sent to the ERP. A Temporal activity can run
twice: a worker that lost its connection may still be working while the next attempt starts. The
row in Postgres decides (record 0003). Replay tests prove that workflow code is deterministic. They
prove nothing about what reached the ERP; the fault matrix does that.

## Consequences

- Reads are retried five times. Steps that only write our own books are retried without limit. The
  posting has one attempt.
- Changing the order of steps needs a new captured history in `tests/workflow`, or old invoices
  cannot continue. The replay test fails first.
- The replay test holds histories from before the patch `release`, two recorded on commit 2950e97
  among them, and histories of the code from commit 2a7cc72 on. Code between 2338882 and 2a7cc72
  ran only in tests: its histories are not kept replayable, and the five recorded then were
  recorded again.
- The compose file runs the Temporal development server. It is a single process with a local
  database and not meant for production.

## Later findings

- A worker can be upgraded while invoices wait: with worker versioning each invoice stays on the
  build that began it ([UPGRADE](../UPGRADE.md)). Then a changed step needs no patch.
- A read that fails five times ends the invoice as held, and its workflow completes. The same
  file does not start a new one, so an outage of the ERP or the model gateway leaves invoices
  that somebody has to start by hand ([RUNBOOK](../RUNBOOK.md#the-erp-is-down)).
- A question waits for a person without a time limit, and nobody is reminded.
- One worker process reads one page file at a time: the lock on the PDF library is held during
  the model call.
