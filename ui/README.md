# Interface

Five screens for an accountant who works through a queue: queue, invoice, reconciliation,
control, exceptions.

In the demo there is a sixth, Lost answer: one recorded run of the same lost ERP answer under three
programs, with counts from `reports/fault_matrix.json` (`make walkthrough`).

## Design direction

1. A working paper and a highlighter: the invoice is on the left, what was checked is marked on it.
2. The yellow marker means one thing only: "this is where the selected value or check stands".
3. Other colour says state: red failed, amber undecided or unknown, green confirmed or posted.
4. Cool grey ground, white sheets, ink text, one ink blue for actions. Light and dark follow the system.
5. IBM Plex Sans with tabular figures; Plex Mono only for references and XPaths.
6. Dense rows and tables. A border separates things that differ; nothing floats or casts a shadow.
7. No icons, no gradients, no charts, no motion that a person did not cause.
8. Words over symbols: states are written out, and the API's sentences are shown as they are.
9. Interface text in English; amounts and dates in French format, as on the invoices.
10. Every screen works by keyboard and at 390 px.

## Run

- `make ui` serves http://127.0.0.1:3200 against the API on port 8200.
- `make ui-test` runs ESLint, `tsc` and Playwright (Chromium) against the stub API.
- `pnpm screenshots` writes the screens to `.plan/reports/ui/`, or to `SCREENSHOTS_DIR`.
- `make demo` runs the interface in Docker (`Dockerfile`). Then `BAP_UI_URL=http://127.0.0.1:3200
  pnpm test` checks the running demo: it resets it, walks the 60-second path and runs axe.

`BAP_API_URL` names the API. `BAP_UI_HOSTS` lists the host names the interface answers to
(default `127.0.0.1,localhost`). There is no login: a person gives a name, kept in a cookie and
written in the audit trail.

The browser never calls the API. Pages are rendered on the server, actions are server actions,
and `/media` and `/stream` pass on page images and the audit stream.

## Stub API

`node tests/stub/server.ts 8200` answers in the shapes of `openapi.json` and refuses to start if
its books do not fit them. `POST /__stub/reset {"scenario": "empty"}` switches to states the demo
cannot show on demand; the list is `SCENARIOS` in `tests/stub/server.ts`. Its invoices are made
from `fixtures/demo` by `.venv/bin/python -m ui.tests.stub.make_data`.

`pnpm types:api` regenerates `src/api/schema.d.ts` from `openapi.json`.
