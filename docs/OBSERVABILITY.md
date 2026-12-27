# Observability

Traces and metrics over OTLP, to a Grafana with Tempo and Prometheus.

## Switch it on

    docker compose --profile observability up -d grafana     # http://127.0.0.1:3201
    export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4327 # OTLP over gRPC

Set the variable for the API, the worker, the ERP and the gateway, then start them. The demo
in Docker takes it from `BAP_OTEL_ENDPOINT`:

    BAP_OTEL_ENDPOINT=http://grafana:4317 make demo

Without it nothing is loaded and nothing is sent. A collector that is down or hangs never delays or
fails an invoice: exports run on their own threads, what cannot be sent is dropped, and a
stop waits at most 3 seconds for them. The exporters read the standard `OTEL_*` variables,
for example `OTEL_METRIC_EXPORT_INTERVAL` (milliseconds, 60000 by default).

## No invoice content

No name, number, reference, IBAN, amount or file name leaves the processes. Exception
messages and URLs carry them, so every span passes a filter that keeps a list of attributes
(`KEPT` in `src/bap/telemetry.py`) and drops all events and status messages. What remains:
ids that Temporal or we make (the workflow id is the SHA-256 of the file), the step, check
names, states, the attempt, the model and token counts, and an error's type. Metric labels
are a state, a check, a result, an outcome, a mode, a phase or a model.

The logs of the processes are not exported. They can carry invoice content.

## Traces

One trace per invoice, from the upload: the API request, the workflow, each activity, each
call to the ERP and to the gateway, and the span of the server that answered. Calls carry
W3C `traceparent`. The gateway sends none to Anthropic.

Spans of the workflow (`StartWorkflow`, `StartActivity`, `RunWorkflow`, `HandleUpdate`,
`CompleteWorkflow`) have no duration: each is a mark, ended at once. So an invoice that waits
for days for a person can be read in Tempo while it waits. The trace shows everything done so
far, its last step is the `record` that wrote the question, and nothing is open. When the
person answers, `HandleUpdate:review` joins the same trace and links to the trace of their
request. The later steps follow. Tempo then shows a trace that lasts days and is mostly
empty. The container keeps traces for a limited time (14 days by default in Tempo): the
audit trail in the database is the record, not Tempo.

To find the trace of an invoice, search in Tempo with TraceQL:

    { span.temporalWorkflowID = "<id of the invoice, with demo- in the demo>" }

After a crash: the spans that the dead process had not sent are lost, at most about one
second of them (`OTEL_BSP_SCHEDULE_DELAY` shortens it), and an activity that was running
never ends its span. In a crash while posting you see the `StartActivity:dispatch` mark with
no `RunActivity` under it, then a gap until the heartbeat is missed, then `close_attempt` and
`reconcile`. A call that had left shows with its parent missing. Spans of an activity have
`bap.attempt`; a second attempt means the first did not report its end.

Model calls of the order agent's command line start a trace of their own at the gateway.

## What the counters count

A counter in an activity counts executions that completed. Temporal runs an activity again
when its result is lost, so a count can be one higher than what happened. The audit trail
is the exact record.

| Metric | Counts |
|---|---|
| `bap_invoices_total{state, approved_by}` | runs of the workflow that recorded their end. `approved_by="person"`: a person approved, or answered for the ledger |
| `bap_checks_total{check, result}` | checks at the decision. The second look before posting is not counted |
| `bap_dispatches_total{outcome}` | attempts to send that were closed: `confirmed`, `rejected`, `unknown` (no answer), `not_sent` |
| `bap_reconciliations_total{outcome}` | unknown outcomes that a search of the ERP ended: `confirmed` or `unresolved` |
| `bap_reconciliation_duration_seconds` | for those, the time from the dispatch to the end of the search |
| `bap_model_calls_total{model, outcome}` | requests the gateway answered: `billed`, `replayed`, `error`, `over_budget` |
| `bap_model_cost_USD_total` | cost of those. For `replayed` it is the list price, and nothing was paid |
| `bap_model_tokens_total{direction}` | their tokens |

The other metrics are gauges. The API reads them from the database at each export, so they
are right after a restart. The gateway reads what is left under its cap from its ledger.

There is no drift metric or alarm: production code computes none.

## Dashboard and what to do

`Bon à payer / Bon à payer`, from `ops/grafana/dashboards/bap.json`. Read it from the top.

| Panel | It says | What to do |
|---|---|---|
| Unresolved: sent and not settled | postings in `dispatched` or `unresolved` now | A few seconds in `dispatched` is normal. If it stays, look whether a worker runs. For `unresolved`, open the invoice in the interface and answer from the ERP's closed ledger. Never post it again by hand |
| Oldest unresolved posting | time since its dispatch | Orange after 2 minutes: find its trace. Red after 30: the alert. The ledger of that day has to be closed and someone has to answer |
| Invoices waiting for a person | open questions: `awaiting_review` and `unresolved` | Work the queue in the interface |
| Oldest one waiting | how long the longest has waited | If it grows from day to day, nobody works the queue |
| May it post alone? | mode, kill switch, certificate | `shadow` and `assisted` never post alone. Kill switch `ON`: nothing is sent; find who turned it on in the audit trail. Certificate `NOT VALID`: the stop of the dial has no threshold for the build of the API; the workers can run another one during an upgrade or after a rollback. The settings page says why. Calibrate again or go back to the certified build |
| Posted alone, share of ended | posted without a person, of all runs that ended in the range | A fall means more goes to people: see the checks |
| How runs ended | posted, held, discrepant, and whether a person approved | `discrepant`: the ERP holds something else than we sent. Settle it in the ERP |
| Checks that did not confirm | which checks failed or could not be judged | One check that rises alone points to a change: a supplier's layout, master data, or the ERP |
| Attempts to send, and reconciliations | outcomes, and the mean time a lost response took to settle | `unknown` rising: the ERP or the network loses responses. `rejected`: the ERP refuses, the invoice's page says why |
| Model cost and budget | billed, replayed, left under the cap | Near the cap the gateway refuses calls and invoices cannot be read. Raising the cap is a decision, not an operation |

## Alerts

Provisioned from `ops/grafana/alerting/bap.yaml`: a posting unresolved for more than 30
minutes, and a certificate that is not valid for 5 minutes. No contact point is set up, so
Grafana shows them and sends nothing.

The certificate rule also fires in a system that has never been calibrated. That is right:
it posts nothing alone.
