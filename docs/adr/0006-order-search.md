# 0006. The order search: set search first, the agent has to earn its place

Date: 2026-12-27. Status: draft. The final numbers come from the calibration and test sets (H7).

## Context

An invoice may name no order, a mistyped one or only some of several. The search proposes the
orders and approves nothing: the proposal becomes an `OrderLink` and goes back through the eleven
checks. It runs only when `order_link` is `missing` (policy, part 2).

## Options

- `fuzzy`: each open order is scored on its own (goods it can take, number similarity, receipt on
  the delivery date or with the delivery note number, receipt quantities); a greedy choice.
- `set_search`: the sets of open orders whose accepted and unbilled quantities cover every billed
  article, with the rules of `bap.match`, and from which no order can be left out. It proposes
  only when exactly one such set exists.
- `agent`: Haiku 5.5 through the Agent SDK with the three read tools of the ERP, in the launcher
  of ADR 0001. Its answer is rejected if it names an order that is missing, closed or of another
  supplier.

## Choices

- The first version proposed the set with the fewest orders, and let the delivery date on the
  invoice decide between equal sets. A review showed that both break R3: the policy holds an
  invoice when several sets fit, and the supplier prints that date. Now a second set of any size
  stops the proposal. On the 100 development cases nothing changed.
- The search tries at most 100,000 sets, which is every set of 16 open orders. Beyond that it
  proposes nothing. Without a limit a supplier with 40 open orders would block the worker.
- The delivery date and delivery note number are not in `InvoiceDoc`. `bap.orders.delivery`
  reads them from the XML and the words on the page, for `fuzzy` and the agent.
- The agent's answer is one JSON object in its last message. The SDK's structured output would
  add a tool to the three.
- Every run is a JSON file: tool calls and final answer. Replaying it needs no key. A file is
  refused when the prompt has changed. The model requests themselves cannot be replayed
  (task 2: the CLI puts date and folder into them).
- An email draft that holds a figure other than the invoice number, its date and the stated
  order numbers is replaced by a fixed text.

## Development results

Seeds 30000 to 30099, on which weights and limits were tuned. These are not the figures of H7.

| Method | Cases | Exact set | Proposed | Wrong among proposed | Abstained | USD per case | Seconds per case |
|---|---|---|---|---|---|---|---|
| set search | 100 | 100 | 89 | 0 | 11 | 0 | 0.4 |
| fuzzy | 100 | 93 | 82 | 0 | 18 | 0 | 0.02 |
| agent, Haiku 5.5 | 100 | 93 | 85 | 3 | 15 | 0.0030 | 16.9 |
| agent, Sonnet 5.6 | first 20 | 20 | 16 | 0 | 4 | 0.033 | 11.9 |

On those first 20, set search and fuzzy also score 20.

## Consequences

Set search is the method to beat and needs no model, key or money. If the calibration and test
sets confirm the picture, H7 is not supported and the agent is switched off. It stays in the
code because the protocol compares it.
