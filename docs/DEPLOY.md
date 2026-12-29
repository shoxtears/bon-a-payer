# Deployment

This runs the demo on a Kubernetes cluster on your own machine. It is for showing and testing the
system. It is not a production setup.

## Run

You need Docker with 8 GB, `terraform` 1.9 or later, `kind` 0.33, `kubectl`, and the environment
of `make setup`. `make deploy-check` also needs `helm` and `kubeconform`. Stop the compose services
of this project first, so that the cluster has the memory.

```
make deploy-local        # build both images, make the cluster bap, install the chart, smoke test
make deploy-local-down   # delete the chart and the cluster
make deploy-check        # check the chart and the Terraform without a cluster
```

The cluster has its own kubeconfig, `var/kind/kubeconfig`. Your `~/.kube/config` is not used.

```
export KUBECONFIG=$PWD/var/kind/kubeconfig
kubectl -n bap get pods
kubectl -n bap port-forward deployment/api 8200:8200    # http://127.0.0.1:8200/api/docs
```

The smoke test (`deploy/smoke.py`) checks four things:

1. A connection that no rule allows (API to gateway) is refused.
2. The demo's books load and its invoices are sent.
3. An invoice uploaded through the API is posted, and the ledger holds one entry for it.
4. The worker pod is deleted while it posts a second invoice. The ledger holds one entry.

Each run uses two of the six spare invoices. After three runs, start over with
`make deploy-local-down`.

The chart replaces the worker without versioning, so it cannot do the upgrade of
[UPGRADE.md](UPGRADE.md). After a change of the workflow, start over with
`make deploy-local-down`.

## The last run

On 29 December 2026, on a local Kubernetes cluster (kind 0.33.0, Kubernetes 1.37.0, one node) on a
Mac with an Apple M4 and macOS 26.6, with Docker Desktop 4.99.0 limited to 7.75 GiB. No model key: the
gateway replayed. `make deploy-local` started with no cluster and passed at the first try.

| Step | Time |
|---|---|
| build `bap-demo` and `bap-ui` (both built before, so mostly from cache) | 34 s |
| Terraform: make the cluster | 36 s |
| Terraform: load the two images | 13 s |
| Terraform: install the chart, until the pods were ready | 25 s |
| smoke test | 56 s |
| `make deploy-local`, all of it | 2 min 45 s |
| `make deploy-local-down` | 35 s |

A first build and a first download of the images take longer and were not timed here.

Memory, sampled every few seconds, so a short spike can be missing: the node held at most 2.7 GiB.
The largest containers were the worker with 1.0 GiB and the api container, which also ran the seed,
with 0.55 GiB.

Shown:

- The API's connection to the gateway was refused, and its connection to the ERP was open.
- The demo's invoices were sent: 14 posted, 10 waiting for a person.
- An uploaded invoice was posted, with one entry in the ERP.
- The worker pod was deleted while it posted a second invoice. A new pod came, the invoice was
  posted, and the ERP held one entry.
- The interface answered through a port-forward on port 3200.
- `make deploy-local-down` removed the cluster `bap` and no other container or named volume.
  Docker's network `kind` and the images stay.

The GitHub workflow [deploy](../.github/workflows/deploy.yml) makes the same cluster on an x86-64
Linux machine and runs the same smoke test. Its first run passed on 29 December 2026.

Not shown: a cloud, more than one node, an upgrade of the chart, the gateway with a key and the
export to a collector.

## The API key

Without a key the gateway replays recorded model answers, and no pod may leave the cluster. To let
the gateway call the model, make a Secret yourself after the first `make deploy-local`. Its file has
one line, `ANTHROPIC_API_KEY=...`, and nothing else.

```
kubectl --kubeconfig var/kind/kubeconfig -n bap create secret generic bap-api-key \
  --from-file=env=/path/to/that/file
make deploy-local KEY_SECRET=bap-api-key
```

Every model call then costs money, those of the smoke test included. Give `KEY_SECRET` on every
later `make deploy-local`; without it the gateway goes back to replay. `deploy-local-down` deletes
the Secret with the cluster.

The gateway's cap counts per cluster: its ledger is on the cluster's volume, so a new cluster starts
at zero. A limit for all clusters belongs on the key itself.

## What is in the cluster

| Pod | What it does | May call |
| --- | --- | --- |
| api | API, and the interface when `ui.enabled` | Postgres, Temporal, ERP |
| worker | the invoice workflow | Postgres, Temporal, ERP, gateway |
| erp | stand-in ERP | nothing |
| gateway | holds the key, caps the spend | port 443 on public addresses, only with a key |
| migrate | applies the database migrations once per release | Postgres |
| postgres | database | nothing |
| temporal | development server | nothing |

The interface runs beside the API (`ui.enabled`). `make deploy-local` builds its image `bap-ui` from
`ui/`, as `docker-compose.yml` does, and gives both images the same tag.

```
kubectl -n bap port-forward deployment/api 3200:3200    # http://127.0.0.1:3200
```

The api pod runs the demo (`BAP_DEMO=1`) with the demo's certificate
(`fixtures/demo/calibration.json`, `BAP_CALIBRATION`). Here the worker has no supervisor, so the
interface's crash button does not kill it: the worker is held for 30 s and goes on. Delete the pod
in that time, as the smoke test does.

## Traces and metrics

Off by default. Give the address of an OTLP/gRPC collector on port 4317:

```
make deploy-local OTEL_ENDPOINT=http://10.1.2.3:4317
```

The API, the worker, the ERP and the gateway then export to it, and may reach that address on that
port and nothing more. A name is refused, because a NetworkPolicy cannot name a host. The address
must be one that the traffic really goes to, such as a machine outside the cluster; a Service address
is not matched reliably. The chart runs no collector, and the Grafana of `docker-compose.yml`
listens on 127.0.0.1 of your machine, which the cluster cannot reach.

## Security, and where it stops

- The ERP and the gateway have **no login**. In their own pods they listen on all addresses
  (`BAP_ERP_LISTEN`, `BAP_GATEWAY_LISTEN`), and the NetworkPolicy is what protects them. kind's
  network plugin enforces it. A cluster whose plugin ignores NetworkPolicy leaves both open.
- A NetworkPolicy sees ports, not paths. The API may reach the ERP to read the ledger, and so it
  could reach the write route and, in the demo, the admin routes. Only the worker books.
- The ERP and the gateway answer to the Host `127.0.0.1`, `localhost` and the names in
  `BAP_ALLOWED_HOSTS`, which the chart sets to the name of each Service. Patterns are refused.
- The API has no login either. It listens on the loopback address of its pod and has no Service.
  Reach it with `kubectl port-forward`.
- "Out of the cluster" is written as port 443 on any public address. A NetworkPolicy cannot name
  `api.anthropic.com`.
- The database password is a fixed local default in `values.yaml`.
- Pods run without root, with a read-only root file system, no capabilities and no service account
  token.

## What a real deployment replaces

| Here | There |
| --- | --- |
| Postgres in one pod | managed Postgres with backups |
| Temporal development server | Temporal Cloud or an operated cluster |
| documents on a volume that api and worker share (one node only) | object storage |
| stand-in ERP | the company's ERP, behind its own login |
| gateway's spend ledger in SQLite | a shared store, so that more than one gateway can run |
| images loaded into kind | a registry, images named by digest |
| Secrets made by hand, a default password | a secret manager |
| port-forward, no login | ingress with TLS and an authenticating proxy that sets `X-User` |
| egress to any public address | an egress proxy or a policy by host name |
| demo mode and its certificate | `BAP_DEMO` off and a calibration made for the software that runs |

The demo certificate certifies nothing about real invoices.

On `SIGTERM` the worker stops taking work, lets what runs end and exits within 30 seconds. A
posting that is cut off anyway is found again in the ERP, and the smoke test proves that path by
deleting the pod with a grace period of one second.
