"""What the documents point at exists, and the README types no result by hand."""

import re
import subprocess
from importlib.util import find_spec
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]

# Links to files and headings that are written later. Empty it when they are there.
LATER = frozenset(
    {
        "docs/media/walkthrough.gif",
        "docs/adr/0003-send-once-then-look.md#the-runs-of-the-fault-matrix",
    }
)

# The only places where a document may use a banned word: the name of a kind of document.
ALLOWED = ("credit notes and late payment penalties",)
BANNED = ("payment", "—")

MARKDOWN = subprocess.run(
    ["git", "ls-files", "*.md"],  # noqa: S607
    cwd=ROOT,
    capture_output=True,
    text=True,
    check=True,
).stdout.split()
FENCE = re.compile(r"^ {0,3}```.*?^ {0,3}```", re.MULTILINE | re.DOTALL)
SPAN = re.compile(r"`[^`\n]+`")
LINK = re.compile(r"\]\(<?([^)\s>]+)")
COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
GENERATED = re.compile(r"<!-- generated:(\S+) -->.*?<!-- /generated:\1 -->", re.DOTALL)


def read(name: str) -> str:
    return (ROOT / name).read_text()


def prose(text: str) -> str:
    return SPAN.sub("", FENCE.sub("", COMMENT.sub("", text)))


def code(text: str) -> str:
    """The fenced blocks, and the spans outside them."""
    text = COMMENT.sub("", text)
    return "\n".join(FENCE.findall(text) + SPAN.findall(FENCE.sub("", text)))


def anchors(path: Path) -> set[str]:
    """The names GitHub gives the headings."""
    headings = re.findall(r"^#+ (.+)$", FENCE.sub("", path.read_text()), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in headings}


def broken(name: str, target: str) -> str | None:
    """The link as a path from the root, if it leads nowhere."""
    path_part, _, anchor = target.partition("#")
    path = (ROOT / name).parent / path_part if path_part else ROOT / name
    known = f"{path.resolve().relative_to(ROOT)}{'#' if anchor else ''}{anchor}"
    if not path.exists() or (anchor and path.suffix == ".md" and anchor not in anchors(path)):
        return known
    return None


@pytest.mark.parametrize("name", MARKDOWN)
def test_every_relative_link_resolves(name: str) -> None:
    targets = [t for t in LINK.findall(prose(read(name))) if not re.match(r"[a-z]+:", t)]
    missing = {found for t in targets if (found := broken(name, t))}
    assert missing <= LATER


@pytest.mark.parametrize("name", MARKDOWN)
def test_every_make_target_exists(name: str) -> None:
    targets = set(re.findall(r"^([a-z][a-z-]*):", read("Makefile"), re.MULTILINE))
    named = set(re.findall(r"(?:^|[`;&] *)make ([a-z][a-z-]*)", code(read(name)), re.MULTILINE))
    assert named <= targets


@pytest.mark.parametrize("name", MARKDOWN)
def test_every_module_run_exists(name: str) -> None:
    modules = re.findall(r"python(?:3)? -m ([A-Za-z_][\w.]*\w)", code(read(name)))
    assert [m for m in modules if find_spec(m) is None] == []


def test_the_result_sections_of_the_readme_hold_no_typed_number() -> None:
    opening, *sections = re.split(r"^## ", read("README.md"), flags=re.MULTILINE)
    results = [s for s in sections if s.startswith(("Results\n", "The ERP loses its response\n"))]
    assert len(results) == 2
    for text in (opening, *results):
        typed = re.sub(r"\]\([^)]*\)|commit [0-9a-f]{7}", "", prose(GENERATED.sub("", text)))
        assert re.findall(r".*\d.*", typed) == []


@pytest.mark.parametrize("name", ["README.md", "docs/CASE.md", "docs/RUNBOOK.md"])
def test_no_banned_word(name: str) -> None:
    text = read(name)
    for allowed in ALLOWED:
        text = text.replace(allowed, "")
    assert [word for word in BANNED if word in text.lower()] == []


def test_the_interview_points_at_lines_that_exist() -> None:
    pointers = re.findall(r"`([\w./-]+):(\d+)`", read("docs/INTERVIEW.md"))
    assert pointers
    for name, line in pointers:
        lines = read(name).splitlines()
        assert int(line) <= len(lines), f"{name}:{line}"
        assert lines[int(line) - 1].strip(), f"{name}:{line}"
