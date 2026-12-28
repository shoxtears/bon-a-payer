# 0001. The Agent SDK runs inside a Temporal activity only through a launcher that contains it

Date: 2026-12-27. Status: accepted. The order agent that it contains is not on the path of an invoice
(record 0006).

## Context

The agent arm calls a model with tools from a Temporal activity. The Claude Agent SDK does not
call the API itself: it starts the Claude Code binary (2.1.358 in SDK 0.2.205) as a child
process. That child could read this machine's login, settings and environment, and could outlive
a killed worker while it keeps spending.

From the documentation and the SDK source:

- `tools=[]` removes every built-in tool. `allowed_tools` only skips the permission prompt.
- `setting_sources=[]` drops user, project and local settings, CLAUDE.md and hooks. Managed
  policy and `~/.claude.json` are still read; `CLAUDE_CONFIG_DIR` moves the latter.
- `strict_mcp_config=True` keeps only the servers in `mcp_servers`.
- The child inherits the parent's environment: `env` is merged over it, and only `CLAUDECODE`
  is removed (`subprocess_cli.py`, `connect`). No option turns this off.
- `max_turns` counts turns. `max_budget_usd` is the CLI's own estimate, checked after a response.

## Measured (macOS, Haiku 5.5, one run per case, `spikes/agent_sdk/result.json`)

- Environment: with the launcher, the child had none of the parent's `CLAUDE*` and `ANTHROPIC*`
  values. The request held one usable tool (ours, plus an inert placeholder of the CLI) and no
  CLAUDE.md. A planted hook and MCP server did not run. Nothing went to another host through the
  proxy variables.
- Login: with a gateway that refuses, the call failed after two requests to the gateway. With no
  key it failed with "Not logged in". It never used the login of this machine.
- Limits: `max_turns=1` ended with `error_max_turns` after the tool call, without an answer.
  `max_budget_usd=0.000001` let one response of 0.0001 USD through, then stopped. Both raise
  `ResultError`. The CLI's cost matched the gateway's ledger to the nano-dollar.
- `SIGKILL` of the worker, heartbeat timeout 5 s, two attempts. Temporal retried the activity
  with "activity Heartbeat timeout"; attempt 2 started 3.4 to 9.2 s after the kill.

| Worker killed during | CLI after the kill, plain | Paid requests sent by the orphan | CLI after the kill, contained | Requests after the kill |
|---|---|---|---|---|
| the tool call | alive 3.6 s | 1 | gone in 0.02 s | 0 |
| a model request | alive 17.3 s | 2, while attempt 2 was running | gone in 0.04 s | 0 |

Contained, the request in flight stays in the ledger as `unknown` at its full reservation
(0.000993 USD), next to the settled rows of attempt 2. The spike cost under 0.01 USD.

## Decision

Keep the Agent SDK, and start it only as below. The spike showed it in `spikes/agent_sdk/`; the
product code is `src/bap/orders/contained.py` and `src/bap/orders/agent.py`.

1. `cli_path` points to `contain.py`, which replaces the environment with an allowlist and then
   execs the bundled binary. `HOME` and `CLAUDE_CONFIG_DIR` are a disposable folder, the key is a
   dummy and the base URL is the gateway.
2. The worker holds the write end of a FIFO. A forked watcher reads it and sends `SIGKILL` to the
   CLI's process group at end of file, which the kernel produces however the worker dies.
3. `tools=[]`, `setting_sources=[]`, `strict_mcp_config=True`, `skills=[]`, `plugins=[]`,
   `permission_mode="dontAsk"`, `max_turns`, `max_budget_usd`, and no CLI retries.

The money limit stays in the gateway. The SDK's limits only shorten a runaway loop.

## Consequences

- Linux is not measured yet. `tests/gateway/test_gateway_containment.py` checks the launcher and
  the watcher without a model on any platform, so CI covers Linux once it runs.
- The watcher acts when the worker process dies. A worker that hangs but lives keeps its CLI
  while Temporal retries elsewhere. A descendant that calls `setsid` would escape; we give the
  model no tool that can start one.
- The CLI adds the working directory, OS version and date to each request. A recording of an
  agent run will not match on another day or in another folder, so the replay demo cannot rely on
  the gateway's recordings for this arm. If it must, use the Messages API with our own tool loop.
- The CLI still lists some built-in skills, plugins and commands. Without the `Skill` and `Agent`
  tools the model cannot use them. An upgrade of the SDK needs a new run of the spike.

Run it again with `make up`, then `spikes/agent_sdk/run.sh`.
- Measured later: after a cancellation of the run, while the worker lives, the program of the agent
  lives about 5 seconds and can still ask the model. It is not on the path of an invoice.
