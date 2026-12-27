"""One Agent SDK query with one in-process tool, on Haiku, through the gateway.

Nothing of the machine reaches it: no built-in tool, no settings, no CLAUDE.md, no login and
no parent environment.
"""

import asyncio
import json
import os
import shlex
import sys
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

import claude_agent_sdk
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ResultMessage,
    SystemMessage,
    create_sdk_mcp_server,
    query,
    tool,
)

HAIKU = "claude-haiku-5-5"
CLI = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
ALLOWED_FROM_PARENT = ("PATH", "LANG", "LC_ALL", "TZ")
SYSTEM_PROMPT = (
    "You check supplier orders. Call lookup_order exactly once, then answer in one sentence."
)


def child_env(parent: Mapping[str, str], workdir: Path, base_url: str) -> dict[str, str]:
    """The environment of the CLI: an allowlist from the parent plus what is set here."""
    kept = {name: parent[name] for name in ALLOWED_FROM_PARENT if name in parent}
    return kept | {
        "HOME": str(workdir),
        "TMPDIR": str(workdir),
        "CLAUDE_CONFIG_DIR": str(workdir / "config"),
        "ANTHROPIC_BASE_URL": base_url,
        "ANTHROPIC_API_KEY": "dummy-key",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,  # background requests use a priced model
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "1024",  # bounds the gateway's reservation
        "CLAUDE_CODE_MAX_RETRIES": "0",  # Temporal is the only layer that retries
        "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
        "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
        "CLAUDE_CODE_DISABLE_TERMINAL_TITLE": "1",
        "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
        "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
        "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1",
        "DISABLE_TELEMETRY": "1",
        "DISABLE_AUTOUPDATER": "1",
        "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    }


@dataclass
class Outcome:
    subtype: str = ""
    is_error: bool = True
    result: str = ""
    num_turns: int = 0
    total_cost_usd: float = 0.0
    loaded: dict[str, object] = field(default_factory=dict[str, object])
    """What the CLI says it loaded, from its init message."""
    error: str = ""


async def agent_call(
    prompt: str,
    *,
    base_url: str,
    workdir: Path,
    label: str,
    tool_delay: float = 0.0,
    contained: bool = True,
    max_turns: int = 3,
    max_budget_usd: float = 0.05,
    env_overrides: Mapping[str, str | None] | None = None,
) -> Outcome:
    """Run one query. ``workdir`` must be an empty or disposable folder.

    The tool writes ``tool-started`` and ``tool-finished`` into it. ``contained=False`` leaves
    out the lifeline, to show what happens without it. ``env_overrides`` is for the spike.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    env = child_env(os.environ, workdir, base_url)
    env["ANTHROPIC_CUSTOM_HEADERS"] = f"x-bap-label: {label}"
    for name, value in (env_overrides or {}).items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value

    @tool("lookup_order", "Look up a purchase order by its number", {"order_number": str})
    async def lookup_order(arguments: dict[str, object]) -> dict[str, object]:
        (workdir / "tool-started").write_text(str(time.time()))
        await asyncio.sleep(tool_delay)
        (workdir / "tool-finished").write_text(str(time.time()))
        text = f"Order {arguments['order_number']} is open: 12 boxes of gloves."
        return {"content": [{"type": "text", "text": text}]}

    lifeline = workdir / "lifeline"
    with suppress(FileNotFoundError):
        lifeline.unlink()
    os.mkfifo(lifeline)
    # Read and write, so that opening does not wait for a reader. Not inherited by children.
    held = os.open(lifeline, os.O_RDWR)
    spec = {
        "cli": str(CLI),
        "env": env,
        "record": str(workdir / "child.json"),
        "lifeline": str(lifeline) if contained else None,
    }
    (workdir / "spec.json").write_text(json.dumps(spec))
    launcher = workdir / "claude"
    contain = Path(__file__).with_name("contain.py")
    command = shlex.join([sys.executable, "-I", "-S", str(contain), str(workdir / "spec.json")])
    launcher.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    launcher.chmod(0o700)

    options = ClaudeAgentOptions(
        cli_path=launcher,
        cwd=workdir,
        model=HAIKU,
        system_prompt=SYSTEM_PROMPT,
        tools=[],  # no built-in tool exists for the model
        allowed_tools=["mcp__bap__lookup_order"],
        permission_mode="dontAsk",
        mcp_servers={"bap": create_sdk_mcp_server("bap", tools=[lookup_order])},
        strict_mcp_config=True,
        setting_sources=[],
        settings='{"disableAllHooks": true}',
        skills=[],
        plugins=[],
        max_turns=max_turns,
        max_budget_usd=max_budget_usd,
        extra_args={"no-session-persistence": None},
    )
    outcome = Outcome()
    try:
        async for message in query(prompt=prompt, options=options):
            if isinstance(message, SystemMessage) and message.subtype == "init":
                keys = ("tools", "mcp_servers", "skills", "plugins", "slash_commands", "agents")
                outcome.loaded = {k: message.data.get(k) for k in (*keys, "apiKeySource")}
            elif isinstance(message, ResultMessage):
                outcome.subtype = message.subtype
                outcome.is_error = message.is_error
                outcome.result = message.result or ""
                outcome.num_turns = message.num_turns
                outcome.total_cost_usd = message.total_cost_usd or 0.0
    except Exception as error:  # the SDK raises plain exceptions for failed runs
        outcome.error = f"{type(error).__name__}: {error}"
    finally:
        os.close(held)  # the watcher kills whatever is left
    return outcome
