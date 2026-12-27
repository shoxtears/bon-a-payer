"""What a certificate was made for: the code that decides and posts, the prompts, the models and
the libraries.

``bap.eval.confirm calibration`` writes a ``Release`` next to the certificates. Code that uses
them compares it with ``release()``. It reads the installed package, so it works without git.
"""

import hashlib
from collections.abc import Mapping
from importlib.metadata import version
from pathlib import Path

from pydantic import JsonValue

import bap
from bap.contracts import Model
from bap.extract.arms import HAIKU, MAX_TOKENS, ModelArm
from bap.orders.agent import MAX_OUTPUT_TOKENS, MAX_TURNS, SYSTEM_PROMPT, WALL_SECONDS
from bap.orders.contained import HAIKU as AGENT_MODEL

# Files and folders of the package that take part in a decision or carry it out.
DECIDES = (
    "contracts.py",
    "db",
    "erp_client.py",
    "extract",
    "match",
    "orders",
    "pipeline.py",
    "read",
    "risk",
    "verify",
    "workflow",
)
# Installed distributions that read, decide or post.
LIBRARIES = (
    "anthropic",
    "claude-agent-sdk",
    "defusedxml",
    "httpx",
    "numpy",
    "onnxruntime",
    "pillow",
    "psycopg",
    "pydantic",
    "pypdf",
    "pypdfium2",
    "rapidfuzz",
    "rapidocr",
    "schwifty",
    "temporalio",
)
# The files that judging an invoice runs, so that comparing its rows checks them. Whatever else
# DECIDES covers, a new file too, was not run by the comparison until it is named here.
# pipeline.py and workflow/activities.py are not named: the rows run their helpers only, not the
# steps of production (LiveSteps and the activities), so a change there needs a review.
ROWS_RUN = frozenset(
    {
        "contracts.py",
        "extract/arms.py",
        "extract/build.py",
        "extract/convert.py",
        "extract/evidence.py",
        "extract/layout.py",
        "extract/router.py",
        "match/__init__.py",
        "match/bank.py",
        "match/binding.py",
        "match/case.py",
        "match/duplicate.py",
        "match/findings.py",
        "match/hybrid.py",
        "match/limits.py",
        "match/normalise.py",
        "match/orders.py",
        "match/parties.py",
        "match/placement.py",
        "match/price.py",
        "match/tax.py",
        "match/values.py",
        "orders/books.py",
        "orders/model.py",
        "orders/set_search.py",
        "read/container.py",
        "read/page.py",
        "read/xml.py",
        "risk/decide.py",
        "verify/__init__.py",
        "verify/header.py",
        "verify/page.py",
        "verify/parties.py",
        "verify/table.py",
        "workflow/allocate.py",
        "workflow/models.py",
        "workflow/posting.py",
    }
)
AGENT_PROMPT = "orders/agent.py:SYSTEM_PROMPT"


class Release(Model):
    code: str
    """One hash over ``files``."""
    files: dict[str, str]
    """The hash of every file that decides or posts, the prompt files among them."""
    prompts: dict[str, str]
    models: dict[str, str]
    settings: dict[str, JsonValue]
    libraries: dict[str, str]
    """Installed versions."""
    calibration_data: str | None = None
    """The hash of the rows that were calibrated on. None for the code that is installed."""


def _sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _files(package: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    for name in DECIDES:
        start = package / name
        for path in [start] if start.is_file() else start.rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts:
                found[path.relative_to(package).as_posix()] = _sha256(path.read_bytes())
    return dict(sorted(found.items()))


def release(package: Path = Path(bap.__file__).parent) -> Release:
    files = _files(package)
    prompts = {name: digest for name, digest in files.items() if "/prompts/" in name}
    prompts[AGENT_PROMPT] = _sha256(SYSTEM_PROMPT.encode())
    return Release(
        code=_sha256("".join(f"{n} {d}\n" for n, d in files.items()).encode()),
        files=files,
        prompts=prompts,
        models={"extraction": HAIKU, "order_agent": AGENT_MODEL},
        libraries={name: version(name) for name in LIBRARIES},
        settings={
            "extraction": {
                "router": "llm-text for a text layer, llm-vision for a scan",
                "thinking": ModelArm.thinking,
                "effort": "low",
                "long_edge": ModelArm.long_edge,
                "max_tokens": MAX_TOKENS,
            },
            "order_agent": {
                "max_turns": MAX_TURNS,
                "max_output_tokens": MAX_OUTPUT_TOKENS,
                "wall_seconds": WALL_SECONDS,
            },
        },
    )


def changed_files(a: Release, b: Release) -> list[str]:
    return sorted(n for n in a.files.keys() | b.files.keys() if a.files.get(n) != b.files.get(n))


def differences(a: Release, b: Release) -> list[str]:
    """What does not match. The calibration data counts only when both name it."""
    found: list[str] = []
    if a.code != b.code:
        named = ", ".join(changed_files(a, b))
        found.append("the code that decides differs" + (f": {named}" if named else ""))
    pairs: tuple[tuple[str, Mapping[str, object], Mapping[str, object]], ...] = (
        ("prompts", a.prompts, b.prompts),
        ("models", a.models, b.models),
        ("settings", a.settings, b.settings),
        ("libraries", a.libraries, b.libraries),
    )
    for what, mine, theirs in pairs:
        found += [
            f"{what}: {key} differs"
            for key in sorted(mine.keys() | theirs.keys())
            if mine.get(key) != theirs.get(key)
        ]
    if a.calibration_data and b.calibration_data and a.calibration_data != b.calibration_data:
        found.append("the calibration data differs")
    return found
