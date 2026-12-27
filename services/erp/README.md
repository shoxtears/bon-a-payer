# ERP

A deliberately poor ERP that stands for the system a customer already has. It imports nothing
from `bap`. `src/bap/erp_client.py` translates between its records and ours.

```
.venv/bin/python -m services.erp              # 127.0.0.1:8201
.venv/bin/python -m services.erp.mcp_server   # read-only order tools over stdio
```

The tool server answers for one supplier and does not start without knowing which. The order agent
sets its two variables.

| Variable | Default | Meaning |
| --- | --- | --- |
| `BAP_ERP_DB` | `var/erp.sqlite3` | The books. |
| `BAP_ERP_PORT` | `8201` | |
| `BAP_ERP_COMMIT_DELAY` | `30` | Seconds; see "Lost responses". |
| `BAP_ERP_ADMIN` | off | `1` enables `/admin/*`. |
| `BAP_SUPPLIER_ID` | none | Tool server only: the supplier it answers for. |
| `BAP_REFUSED_READS` | none | Tool server only: the file that lists every refused read. |

## Interface

Records use the ERP's own names (`services/erp/shapes.py`). Dates are `YYYYMMDD` strings and
amounts are decimal strings. Lists come in pages of 50 (`PAGE`, `NB_PAGES`).

- `GET /api/tiers` lists all suppliers. `GET /api/commandes?NO_CDE=` returns one order, whoever
  the supplier is.
- `GET /api/societe`, `/api/tiers?CODE_FRS=`, `/api/articles?CODE_FRS=`,
  `/api/commandes?CODE_FRS=`, `/api/receptions?NO_CDE=`, `/api/factures?CODE_FRS=`
- `POST /api/ecritures` books an invoice and returns `NO_ECR`.
- `GET /api/ecritures?reference=` returns committed entries whose free-text reference is exactly
  this one.
- `GET /api/journal/{YYYY-MM-DD}` is the end-of-day ledger. It answers 409 until the day is closed.

## Limits

- There is no idempotency key. The same invoice sent twice is booked twice.
- Lines (`LIGNES`) are optional in a booking. An invoice booked without them adds nothing to the
  billed quantities of an order.

### Refusals

`POST /api/ecritures` answers 422 with `CODE_ERR` and `MOTIF` when it refuses an invoice. The
codes are:

| `CODE_ERR` | Meaning |
| --- | --- |
| `FRS_BLOQUE` | The supplier account is blocked. |

The ERP books nothing when it answers 422 with one of these codes. Any other answer says nothing
about whether the invoice was booked.

### Lost responses

A booking whose response was lost can still appear up to `BAP_ERP_COMMIT_DELAY` seconds later
(30 in production). An empty search before that proves nothing. The injected `late_commit` fault
can be told to take longer than this limit.

### The end-of-day ledger

The ERP has one open accounting day. It starts on the date the database is created and moves
forward only when `POST /admin/close-day` closes it. Closing books every pending late commit into
that day, whatever its delay, so nothing received before the closing can appear afterwards. The
journal of a closed day is therefore authoritative.

## Admin

- `POST /admin/faults` `{"reference", "kind", "delay"}` queues a fault for the next booking with
  that reference. Kinds: `none`, `drop_response`, `late_commit`, `lost_request`,
  `error_500_before`, `error_500_after`, `timeout`, `timeout_no_commit`, `reject`, `error_422_after`. `delay` is in
  seconds: for `late_commit` it defaults to the commit delay, for the timeouts to 60.
- `POST /admin/load` adds a world to the books. `POST /admin/reset` empties everything.
- `POST /admin/close-day` returns the day it closed.
- `GET /admin/audit` lists every request, fault and commit with its time.
