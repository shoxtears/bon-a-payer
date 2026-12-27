"""Stand in for the Claude Code binary: clean the environment, tie its life to the worker, exec it.

The SDK merges the parent's whole environment into the child's, and leaves the child running
when the parent is killed. It runs this file as ``cli_path``, through a two line shell script.
Standard library only; works on macOS and Linux.
"""

import contextlib
import json
import os
import signal
import sys

# Set by the SDK transport itself, after the parent's values.
SDK_VARIABLES = ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_AGENT_SDK_VERSION", "PWD")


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
