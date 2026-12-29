# Runbook

For the person on call. It approves and posts invoices; it never pays. The commands were run against
the demo on 29 December 2026. What was not run says so.

## Before anything

The interface is at http://127.0.0.1:3200, the API at http://127.0.0.1:8200/api/docs. The pages are
Queue, Exceptions, Reconciliation and Control. There is no login: the name you give is written into
the audit trail.

The commands below assume the demo (`make demo`). Outside the demo the database is `bap`, the task
queue `bap-invoices`, and workflow ids have no `demo-` in front.

```
API=http://127.0.0.1:8200
ID=<sha-256 of the file, from the address of the invoice page>
curl -s "$API/api/invoices/$ID"                                   # state, checks, audit trail
curl -s "$API/api/settings"                                       # mode, kill switch, certificate
docker compose --profile demo logs --since 1h api worker erp gateway
docker compose --profile observability up -d grafana              # http://127.0.0.1:3201
```

Metrics and alerts are described in [OBSERVABILITY](OBSERVABILITY.md). No alert is sent anywhere:
Grafana only shows them.

Never do these: edit a row of `postings` or `events` by hand, book in the ERP an invoice that the
system may still send, or restart a posting by deleting its workflow.

How long the demo takes, measured on 29 December 2026 on an Apple M4 with 16 GB of memory, of which
Docker had 7.7 GiB and 10 CPUs:

| | Time |
| --- | --- |
| Building the two images without a layer cache, base images already there | 63 s |
| `make demo` with built images and an empty demo: 24 invoices read and settled | 55 s |
| `make demo` again, the invoices already there | 17 s |

The first run also downloads the base images, Postgres and Temporal, which is not in these figures.

The demo replays recorded model answers. For live calls the gateway needs `BAP_GATEWAY_MODE=live` and
`BAP_KEY_FILE`, the path of a file with a line `ANTHROPIC_API_KEY=...`. No other part reads the key.

## Posting unresolved

**You see:** Queue, tab "Unresolved", and Reconciliation, "What is not known". Metric
`bap_postings_unresolved_age_seconds` (alert after 30 minutes). Detail such as "not found in the ERP
after the commit delay" or "the ERP could not be searched".

**It means:** the invoice was sent, or may have been, and nobody knows whether the ERP booked it.

**Do:** note the reference. Wait until the accounting day is closed in the ERP. Then give that day on
the Reconciliation page, "Settle on this ledger". If the ledger holds the invoice, it is confirmed.
If a closed day does not hold it, the posting is released and sent once more after a new look. If the
ERP holds something else under the reference, name the entry that stands for this invoice.

```
curl -s "$API/api/ledger?reference=<reference>"
curl -s -X POST "$API/api/invoices/$ID/resolve" -H 'X-User: <your name>' \
  -H 'Content-Type: application/json' \
  -d '{"attempt": <attempt>, "day": "<YYYY-MM-DD>", "reason": "<why>"}'
```

In the demo the day is closed with the simulator's admin route:

```
docker compose --profile demo exec -T erp python -c "import urllib.request; print(urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8201/admin/close-day', method='POST')).read())"
```

It prints the closed day as `YYYYMMDD`; `resolve` wants `YYYY-MM-DD`. The answer `{"state": "ready"}`
means that the posting was released and is sent once more.

**Never:** book it by hand while the day is open. A late booking would make it two.

## Posting discrepant

**You see:** Exceptions. The invoice is "Discrepant" and the detail says what differs.

**It means:** the ERP holds more than one entry under our reference, or one that differs from what was
sent, and a person accepted it. It is never counted as posted.

**Do:** compare the entries with the document and correct them in the ERP by its normal reversal.
The row stays `DISCREPANT`, so a later invoice for the same goods goes to a person.

**Never:** send the file again to "fix" it.

## Held under another number

**You see:** a held invoice whose reason reads "this file is already in the ledger as number N, entry
E", or "already posted / being posted by ...".

**It means:** the same file, or the same supplier, number, currency and total, was posted before. After
a corrected number or total nothing else is sent for this file.

**Do:** open entry E in the ERP. If the number there is wrong, correct it in the ERP. If the invoice
is a second bill for the same goods, ask the supplier.

**Never:** change the number to get it through.

## Kill switch

**You see:** "Kill switch on" in the header; metric `bap_kill_switch` is 1. Questions say "the kill
switch is on" or "the kill switch stopped the posting".

**It means:** nothing new is sent to the ERP, also not after an approval. A request that had already
left goes on and is still followed to its end.

**Do:** turn it on from Control when something posts wrongly. Find who turned it on in the audit
trail ("kill switch changed").

```
curl -s -X PUT "$API/api/settings" -H 'X-User: <your name>' \
  -H 'Content-Type: application/json' -d '{"kill_switch": true}'
```

**Never:** stop the database to stop posting.

## The certificate does not fit the software

**You see:** Control says "No stop is certified for the software that is running", with the
differences. Metric `bap_certificate_valid` is 0 (alert after 5 minutes). Every invoice waits for a
person.

**It means:** the code that decides, a prompt, a model, a setting or a library differs from the one
the thresholds were calibrated with. During an upgrade the API and the workers can differ.

**Do:** go back to the certified build ([UPGRADE](UPGRADE.md)), or calibrate again. If the change
cannot alter any decision, the certificate can be issued again. The program reads the calibration set
from stored answers, refuses if any row comes out different, and wants a statement of what else was
checked, because comparing rows does not run the steps that post:

```
.venv/bin/python -m bap.eval.confirm reissue --reviewed "<what was checked and by which tests>"
make demo-certificate          # the demo's own thresholds, from the dev set
```

`reissue` takes about 5 minutes and needs the stored answers in `var/answers`, which are not in git.
Without them it reads every page again. It prints `page readings: 0 requests to send` and
`wrote the new release to reports/v2/calibration.json`. `make demo-certificate` takes about 20
seconds. Both were last run on 29 December 2026 for a repaired worker.

**Never:** use `--reviewed` for a change you have not read and tested.

## Drift

**You see:** in Grafana, "Checks that did not confirm" rises for one check, or "Posted alone, share of
ended" falls. The running system has no drift alarm. The test in `src/bap/risk/drift.py` runs in the
evaluation only.

**It means:** recent invoices are unlike those of calibration: a new layout, new prices, bad master
data. The bound does not cover them. A drift test stayed silent for two new kinds of document
([EVALUATION](EVALUATION.md)).

**Do:** find the supplier and the check. If the sample of approved invoices shows more errors than the
bound allows, set the mode to assisted.

**Never:** move the dial to a looser stop to get the share back.

## The ERP is down

**You see:** new invoices end "Held" with "the invoice could not be read or checked"; waiting ones ask
"the posting could not be prepared"; sent ones turn unresolved with "the ERP could not be searched".

**It means:** reads are tried five times, over about 15 seconds of waiting plus the calls themselves.
A request that had left is never sent again by itself.

**Do:** bring the ERP back. Answer the questions and the ledger entries. The held ones need a new run:
**sending the same file again does nothing**, because its workflow has completed. Start it by hand,
once per held file, after checking that the ERP does not hold the invoice:

```
docker compose exec temporal temporal workflow start --address 127.0.0.1:7233 \
  --type InvoiceWorkflow --task-queue bap-demo --workflow-id "demo-$ID" \
  --input "{\"document\": \"$ID\", \"received_on\": \"<YYYY-MM-DD>\"}"
```

**Never:** change one byte of the file to make it "new" without checking the ERP first.

## Worker lost during a posting

**You see:** the audit trail shows "Marked as sent to the ERP" and no answer. In the demo,
"Worker killed". Metric `bap_postings_open{state="dispatched"}` stays above 0.

**It means:** Temporal notices after the heartbeat timeout of 10 seconds. The next worker does not send
again. It searches the ERP by the reference.

**Do:** start a worker. It finds the entry, or after the delay and margin asks for the ledger.

```
docker compose --profile demo up -d worker
make up && make worker                           # outside the demo
```

**Never:** terminate the workflow. A posting in flight would then have nobody to ask about it until a
new run adopts it.

## Model gateway at its cap

**You see:** the gateway log says "this call can cost ... are spent or reserved" (HTTP 402). Invoices
that need a reading end "Held". Metric `bap_gateway_cap_remaining_USD`. The demo replays recorded
answers and costs nothing.

**It means:** the spend cap of the gateway is reached. It is a fixed number in
`services/gateway/app.py`.

**Do:** decide whether to spend more. Raising the cap is a decision, not an operation. Afterwards,
start the held invoices again as under "The ERP is down".

```
docker compose --profile demo exec -T gateway python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8202/spend').read())"
curl -s http://127.0.0.1:8202/spend              # outside the demo
```

**Never:** point the worker at the provider directly. The key belongs to the gateway.

## Temporal restored from a backup

Not tried.

**You see:** invoices "Stopped" that the database knows, or old workflows that run again.

**It means:** Temporal's memory is older than the database. The row in Postgres still decides what may
be sent: only a `READY` row can be marked as sent, once. A workflow that replays an old step finds the
row already moved and follows it.

**Do:** turn the kill switch on first. Check that each unfinished invoice has a running workflow. Send
a "Stopped" file again. Compare the ledger with the postings before turning the switch off.

```
docker compose exec temporal temporal workflow list --address 127.0.0.1:7233
```

**Never:** restore Postgres to an earlier point and let workers run. It would forget what was sent.

## A stuck READY row

**You see:** `bap_postings_open{state="ready"}` above 0 for more than a minute.

**It means:** a reservation that nobody is sending. The API's sweeper turns it into `VOID` every 30
seconds if its workflow has ended or is unknown. It cannot if the API is down or Temporal does not
answer. If the workflow still runs, the row belongs to it.

**Do:** make sure the API runs and Temporal is healthy. Then read the row.

```
docker compose exec postgres psql -U bap -d bap_demo \
  -c "SELECT business_key, state, attempt, workflow_id, detail FROM postings WHERE state = 'ready'"
```

**Never:** delete the row or set its state by hand.

## Upgrading the worker with open workflows

**You see:** a new build, and invoices that wait for days.

**It means:** an invoice must finish on code that can continue its history.

**Do:** follow [UPGRADE](UPGRADE.md): worker versioning, old workers kept until their invoices end.

```
docker compose --profile demo exec -T worker python -m ops.upgrade.deployment build-id   # in the new image
.venv/bin/python -m ops.upgrade.deployment current <id>
.venv/bin/python -m ops.upgrade.deployment show
docker compose exec -T temporal temporal workflow show --address 127.0.0.1:7233 \
  --workflow-id <workflow id> --output json > history.json
.venv/bin/python -m ops.upgrade.replay history.json       # exit status 0: this code can continue it
```

`BAP_TASK_QUEUE` names the deployment, `bap-invoices` if it is not set. `show` fails with "no Worker
Deployment found" until a worker with `BAP_WORKER_VERSIONING=1` has polled that queue. `current`
changes where new invoices go. It waits 30 seconds for a worker of that build and then fails.

**Never:** edit a history, or remove the old build while it has open invoices.

## A document of an unseen kind was approved

**You see:** nothing on its own. No check fails and no alarm fires. It is found by the weekly random
sample of approved invoices, by a supplier's statement, or by the accountant who knows the supplier.

**It means:** version 2 recognised it as an ordinary invoice. It reads titles, stamps and XML codes,
and neither sentences nor the amount due.

**Do:** reverse the booking in the ERP by its normal procedure, and check that nothing was paid. Set
the mode to assisted. Look for other documents of the same supplier and kind among the approved ones.
Extend the check, calibrate again, and only then return to automatic.

```
curl -s -X PUT "$API/api/settings" -H 'X-User: <your name>' \
  -H 'Content-Type: application/json' -d '{"mode": "assisted"}'
curl -s "$API/api/invoices?view=posted&limit=100"
```

**Never:** delete the record of the posting. The audit trail is the proof of what happened.
