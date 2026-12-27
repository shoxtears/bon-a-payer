# Upgrading and rolling back the worker

An invoice can wait days for a person. The worker is replaced in the meantime. With worker
versioning, every invoice finishes on the build that began it, new invoices go to the build you
choose, and going back is the same command with the older build.

`make upgrade-demo` shows it with two builds, ten invoices and one rollback (`make up` first).

## What versions are

A worker's build ID is the hash that the audit trail records as `release`: the code of the
package that decides and posts (workflow and activities), the prompts, the models, the settings
and the library versions (`bap.risk.release`). Any change to one of these is a new version.
Thresholds, the dial, the mode and the kill switch are data. They are not in the ID, and workers
that differ only there are one version to Temporal.

Invoices are **pinned**: each stays on one build, its activities included. So the `decided` event
and the worker that wrote it name the same build. The other choice, auto-upgrade, would move a
waiting invoice to the new build at its next step. Its code would then have to continue every
older history, and after a rollback the older code would have to continue histories of the newer
one. Both fail as soon as a step is added, and the invoice stops.

## Turning it on

Versioning is off unless the worker has `BAP_WORKER_VERSIONING=1`. It needs Temporal Server
1.29.1 or later. The deployment has the name of the task queue, `bap-invoices` by default.

1. Turn it on **without changing the code**: restart the workers with the variable, then make
   their build current. Until a build is current, a versioned worker gets no invoice.
2. Invoices that were already waiting take the next step on the current build and are pinned
   from then on. With the same code their history fits. If the code changes in the same step,
   the change needs `workflow.patched`.

## Stopping a worker

On SIGTERM and SIGINT a worker takes no new work, lets running activities finish for up to
20 seconds and exits 0. Give it a grace period of 30 seconds. A dispatch starts to send within 5
seconds of its mark and its request ends 10 seconds later, so it records the answer of the ERP.
What is still running after 20 seconds, such as a long model call, has failed for Temporal and
runs again on the next worker of the build. A dispatch is not repeated: the next worker looks in
the ERP.

A worker that is killed is the case of the fault matrix. Temporal notices after the heartbeat
timeout of 10 seconds, and the posting is found the same way.

## Deploying a new build

1. Keep the old image and its workers running. Keep its calibration report with it
   (`BAP_CALIBRATION`); a report for other software certifies nothing.
2. Apply the migrations of the new build: `python -m bap.db.migrate`.
3. Start workers of the new build next to the old ones, with `BAP_WORKER_VERSIONING=1`.
4. Get its ID and make it current:

       python -m ops.upgrade.deployment build-id          # run in the new image
       python -m ops.upgrade.deployment current <id>

   or `temporal worker deployment set-current-version --deployment-name bap-invoices
   --build-id <id>`.
5. Watch `python -m ops.upgrade.deployment show`. Stop the old workers when the old build has no
   open invoice.

## Rolling back

    python -m ops.upgrade.deployment current <older id>

New invoices go to the older build from then on. Start its workers first if they were stopped.

**Invoices that the newer build began stay on it.** Their histories have steps that the older
code does not know, so they cannot move. Keep the newer workers running until they have ended.

If the newer build is being rolled back because it cannot finish them, the choices are:

- Fix it forward: deploy a third build whose workflow code makes the same steps as the broken
  one, check it against the open histories (`python -m ops.upgrade.replay <history.json>`), and
  move the invoices to it with `temporal workflow update-options
  --versioning-override-behavior pinned --versioning-override-deployment-name bap-invoices
  --versioning-override-build-id <id>`. Not tried here.
- Turn on the kill switch first if the broken build must not send anything.

No step of either path edits a history by hand.

## What keeping an old version costs

- One set of workers per build that still has open invoices, with the same memory and the same
  access to the database, the ERP and the model gateway. An idle worker of the demo held 40 to
  320 MiB on macOS. The wait has no limit, so neither has this. A deployment every week with
  waits of two weeks means three builds running.
- The old image must be kept as it was, libraries included.
- A waiting invoice whose workers are stopped is not lost. It does not move until a worker of
  its build polls again. Temporal still reports it as running, so the interface shows its last
  phase from the database and nothing unusual: an open question stays in the queue, and each
  answer ends with 503 after 20 seconds.
- A build with a `DISPATCHED` or `UNRESOLVED` posting needs its workers back first. Nobody
  reconciles such a posting without them. With telemetry on, the only sign is the alert after
  30 minutes.
- Fixing a fault in the old code does not reach its invoices by itself. It takes a new build
  and the override above.
- The API and the sweeper are not versioned. They must be able to start, answer and ask after
  invoices of every running build.

To find what is holding a build open:
`temporal workflow list --query "TemporalWorkerDeploymentVersion='bap-invoices:<id>' AND
ExecutionStatus='Running'"`.

## The database

Migrations only add: new tables, new columns that are nullable or have a default, wider
constraints. Older workers keep running on the newer schema, during the upgrade and after a
rollback. A rollback never removes a migration.

Before a release, run the older code's store tests on the newer schema, from a checkout of the
older version:

    BAP_MIGRATIONS=<newer>/src/bap/db/migrations python -m pytest -m services \
        -p ops.upgrade.new_schema tests/workflow/test_state_machine.py tests/workflow/test_worker.py

## Versioning and patches

`workflow.patched("release")` stays. It serves the histories recorded before it, and invoices
that were open when versioning was turned on. A later change needs no patch, because an invoice
never changes its code. It needs one only if it must reach invoices that are already open.
