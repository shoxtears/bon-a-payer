"""Run the Claude Code binary of the Agent SDK with nothing of this machine in reach.

The SDK merges the parent's whole environment into the child's and leaves the child running
when the parent is killed (docs/adr/0001). So ``cli_path`` is a two line shell script that runs
this file, which cleans the environment, ties the child's life to the worker and execs the CLI.

Standard library only: it also runs as a script under ``python -I -S``.
"""

import contextlib
import json
import os
import shlex
import signal
import sys
from collections.abc import Generator, Mapping
from pathlib import Path

HAIKU = "claude-haiku-5-5"
ALLOWED_FROM_PARENT = ("PATH", "LANG", "LC_ALL", "TZ")
# Set by the SDK transport itself, after the parent's values.
SDK_VARIABLES = ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "PWD")


def child_env(
    parent: Mapping[str, str], workdir: Path, base_url: str, *, max_output_tokens: int = 1024
) -> dict[str, str]:
    """The environment of the CLI: an allowlist from the parent plus what is set here."""
    kept = {name: parent[name] for name in ALLOWED_FROM_PARENT if name in parent}
    return kept | {
        "HOME": str(workdir),
        "TMPDIR": str(workdir),
        "CLAUDE_CONFIG_DIR": str(workdir / "config"),
        "ANTHROPIC_BASE_URL": base_url,
        "ANTHROPIC_API_KEY": "dummy-key",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": HAIKU,  # background requests use a priced model
        "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_output_tokens),  # bounds the reservation
        "CLAUDE_CODE_MAX_RETRIES": "0",  # the caller is the only layer that retries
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


@contextlib.contextmanager
def launcher(
    workdir: Path, cli: Path, env: Mapping[str, str], *, contained: bool = True
) -> Generator[Path]:
    """The script to pass as ``cli_path``. Leaving the block kills whatever it started.

    ``workdir`` must be an empty or disposable folder. ``contained=False`` leaves out the
    lifeline, to show what happens without it.
    """
    lifeline = workdir / "lifeline"
    with contextlib.suppress(FileNotFoundError):
        lifeline.unlink()
    os.mkfifo(lifeline)
    # Read and write, so that opening does not wait for a reader. Not inherited by children.
    held = os.open(lifeline, os.O_RDWR)
    try:
        spec = {
            "cli": str(cli),
            "env": dict(env),
            "record": str(workdir / "child.json"),
            "lifeline": str(lifeline) if contained else None,
        }
        (workdir / "spec.json").write_text(json.dumps(spec))
        script = workdir / "claude"
        command = shlex.join(
            [sys.executable, "-I", "-S", str(Path(__file__)), str(workdir / "spec.json")]
        )
        script.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
        script.chmod(0o700)
        yield script
    finally:
        os.close(held)  # the watcher kills whatever is left


def watch(lifeline: str, group: int) -> None:
    """Kill the process group once nothing holds the write end of ``lifeline``.

    The kernel closes that end when the worker dies, however it dies.
    """
    os.setsid()  # leave the group that is about to be killed
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):  # holding the SDK's pipes would hide the CLI's exit from it
        os.dup2(null, fd)
    reader = os.open(lifeline, os.O_RDONLY | os.O_NONBLOCK)  # returns without a writer
    os.set_blocking(reader, True)
    while os.read(reader, 512):  # end of file: no writer left
        pass
    with contextlib.suppress(ProcessLookupError):
        os.killpg(group, signal.SIGKILL)


def main() -> None:
    with open(sys.argv[1]) as file:
        spec = json.load(file)
    environment = spec["env"] | {k: os.environ[k] for k in SDK_VARIABLES if k in os.environ}
    with open(spec["record"], "w") as file:
        json.dump({"pid": os.getpid(), "env": environment}, file)
    if spec["lifeline"]:
        os.setpgid(0, 0)  # the CLI and whatever it starts form one group
        group = os.getpid()
        if os.fork() == 0:
            watch(spec["lifeline"], group)
            os._exit(0)
    os.execve(spec["cli"], [spec["cli"], *sys.argv[2:]], environment)  # noqa: S606


if __name__ == "__main__":
    main()
