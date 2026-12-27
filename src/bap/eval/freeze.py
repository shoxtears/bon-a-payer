"""``docs/FREEZE.json``: what the protocol fixes before a confirmatory set is opened.

The file records the commit, the prompts, the model IDs, the settings and the hash of every
file that decides a result. It matches the working tree while none of these has changed.
"""

import hashlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from pydantic import JsonValue

from bap.contracts import Model
from bap.eval import baselines
from bap.extract.arms import HAIKU, MAX_TOKENS, ModelArm
from bap.orders.agent import MAX_OUTPUT_TOKENS, MAX_TURNS, SYSTEM_PROMPT, WALL_SECONDS
from bap.orders.contained import HAIKU as AGENT_MODEL
from bap.risk import drift
from bap.risk.calibrate import STOPS

FILE = Path("docs/FREEZE.json")
PATHS = (
    "src/bap",
    "services/gateway",
    "services/erp",
    "docs/POLICY.md",
    "docs/PREREGISTRATION.md",
    "data/manifests",
    "uv.lock",
)
# These write or show results and judge nothing.
NOT_FROZEN = (
    "src/bap/demo/",
    "src/bap/workflow/worker.py",
    "src/bap/eval/report.py",
    "src/bap/eval/figures.py",
)
AGENT_PROMPT = "src/bap/orders/agent.py:SYSTEM_PROMPT"


class Freeze(Model):
    frozen_at: datetime
    reason: str | None = None
    """Why an earlier freeze was replaced."""
    git_commit: str
    models: dict[str, str]
    prompts: dict[str, str]
    settings: dict[str, JsonValue]
    files: dict[str, str]


class Refused(Exception):
    """A freeze or an opening that the protocol does not allow."""


def git(root: Path, *args: str) -> str:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def head(root: Path) -> str:
    return git(root, "rev-parse", "HEAD").strip()


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _files(root: Path) -> dict[str, str]:
    listed = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "--", *PATHS)
    return {
        name: _sha256((root / name).read_bytes())
        for name in sorted(listed.splitlines())
        if not name.startswith(NOT_FROZEN) and (root / name).is_file()
    }


def current(root: Path = Path()) -> Freeze:
    """What a freeze of the working tree would record."""
    files = _files(root)
    prompts = {name: digest for name, digest in files.items() if "/prompts/" in name}
    prompts[AGENT_PROMPT] = _sha256(SYSTEM_PROMPT.encode())
    return Freeze(
        frozen_at=datetime.now(UTC),
        git_commit=head(root),
        models={"extraction": HAIKU, "baselines": HAIKU, "order_agent": AGENT_MODEL},
        prompts=prompts,
        settings={
            "extraction": {
                "router": "llm-text for a text layer, llm-vision for a scan",
                "thinking": ModelArm.thinking,
                "effort": "low",
                "long_edge": ModelArm.long_edge,
                "max_tokens": MAX_TOKENS,
            },
            "baselines": {"max_tokens": baselines.MAX_TOKENS, "tie_seed": baselines.SEED},
            "order_agent": {
                "max_turns": MAX_TURNS,
                "max_output_tokens": MAX_OUTPUT_TOKENS,
                "wall_seconds": WALL_SECONDS,
            },
            "stops": [stop.model_dump(mode="json") for stop in STOPS],
            "drift": {"window": 100, "level": drift.LEVEL},
        },
        files=files,
    )


def load(root: Path = Path()) -> Freeze:
    path = root / FILE
    if not path.exists():
        raise Refused(f"{FILE} is missing: run python -m bap.eval freeze first")
    return Freeze.model_validate_json(path.read_bytes())


def differences(frozen: Freeze, root: Path = Path()) -> list[str]:
    """Why the working tree is not the one that was frozen. Empty when it is."""
    now = current(root)
    found: list[str] = []
    for name in ("models", "prompts", "settings", "files"):
        before: dict[str, object] = getattr(frozen, name)
        after: dict[str, object] = getattr(now, name)
        found += [
            f"{name}: {key} differs"
            for key in sorted(before.keys() | after.keys())
            if before.get(key) != after.get(key)
        ]
    try:
        git(root, "merge-base", "--is-ancestor", frozen.git_commit, "HEAD")
    except subprocess.CalledProcessError:
        found.append(f"commit: {frozen.git_commit[:12]} is not part of the history of HEAD")
    return found


def freeze(root: Path = Path(), *, reason: str | None = None, opened: bool = False) -> Freeze:
    """Write the freeze of a committed tree. After a set was opened it needs a reason."""
    if dirty := git(root, "status", "--porcelain", "--", *PATHS).splitlines():
        dirty = [line for line in dirty if not line[3:].startswith(NOT_FROZEN)]
    if dirty:
        raise Refused("commit first, these files are not committed:\n" + "\n".join(dirty))
    if opened and reason is None:
        raise Refused("a set was opened already: a new freeze needs --again with the reason")
    frozen = current(root).model_copy(update={"reason": reason})
    (root / FILE).write_text(frozen.model_dump_json(indent=1) + "\n")
    return frozen
