"""The sealed archive of version 2 (protocol section 8): the generator of its two new sets.

``python -m bap.eval unseal`` unpacks it, once version 2 is frozen. ``check-sets`` then draws
every earlier set again, so that the new generator is known to give the same bytes.
"""

import hashlib
import io
import re
import subprocess
import tarfile
from functools import cache
from pathlib import Path, PurePosixPath

ARCHIVE = Path("data/sealed/unseen.tar.gz")
PROTOCOL = Path("docs/PREREGISTRATION.md")
BASE = "16c717f"
"""The commit whose generator the archive was made from."""
FOLDERS = ("src/bap/foundry", "tests/foundry")
REPORT = ("sealed/REPORT.md", "data/sealed/REPORT.md")
MARK = Path("src/bap/foundry/unseen.py")
"""It comes with the archive."""


class NotTheArchive(Exception):
    """The archive is missing, is not the one the protocol names, or holds what it may not."""


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def protocol_sha256(root: Path) -> str:
    found: list[str] = re.findall(r"SHA-256\s+`([0-9a-f]{64})`", (root / PROTOCOL).read_text())
    if len(found) != 1:
        raise NotTheArchive(f"{PROTOCOL} does not name one SHA-256 of the archive")
    return found[0]


def _target(name: str) -> str:
    """Where a file of the archive goes."""
    if name == REPORT[0]:
        return REPORT[1]
    path = PurePosixPath(name)
    inside = any(path.is_relative_to(folder) for folder in FOLDERS)
    if path.is_absolute() or ".." in path.parts or not inside:
        raise NotTheArchive(f"the archive holds {name}, which is outside {', '.join(FOLDERS)}")
    return path.as_posix()


@cache
def _members(content: bytes) -> dict[str, bytes]:
    found: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        for member in archive:
            if member.isdir():
                continue
            stream = archive.extractfile(member) if member.isfile() else None
            if stream is None:
                raise NotTheArchive(f"{member.name} is no plain file")
            found[_target(member.name.removeprefix("./"))] = stream.read()
    return found


def members(root: Path) -> dict[str, bytes]:
    """By target path, the files of the archive that the protocol names."""
    path = root / ARCHIVE
    if not path.is_file():
        raise NotTheArchive(f"{ARCHIVE} is missing")
    content = path.read_bytes()
    if sha256(content) != (named := protocol_sha256(root)):
        raise NotTheArchive(f"{ARCHIVE} is not the archive of the protocol ({named[:12]})")
    return _members(content)


def unpacked(root: Path) -> bool:
    return (root / MARK).exists()


def accepts(root: Path, name: str, digest: str | None) -> bool:
    """Whether a file may differ from the freeze: it has the bytes of the archive, or it is the
    manifest of a set that only the archive can draw.
    """
    if name in ("data/manifests/unseen-kinds.json", "data/manifests/unusual-wording.json"):
        return unpacked(root)
    if not unpacked(root) or digest is None:
        return False
    content = members(root).get(name)
    return content is not None and sha256(content) == digest


def _original(root: Path, base: str, name: str) -> bytes | None:
    done = subprocess.run(  # noqa: S603
        ["git", "show", f"{base}:{name}"],  # noqa: S607
        cwd=root,
        capture_output=True,
        check=False,
    )
    return done.stdout if done.returncode == 0 else None


def unpack(root: Path, base: str = BASE) -> list[str]:
    """Write the files of the archive and name those that existed. A file is replaced only if
    it has the bytes that the archive was made from.
    """
    files = members(root)
    changed: list[str] = []
    for name, content in files.items():
        path = root / name
        if not path.exists():
            continue
        current = path.read_bytes()
        if current == content:
            continue
        if current != _original(root, base, name):
            raise NotTheArchive(f"{name} is not as in {base}: the archive would undo a change")
        changed.append(name)
    # The mark first and each file whole: if this stops halfway, what was written is accepted
    # as part of the archive, and unsealing again finishes it.
    staging = root / "var/unseal.part"
    staging.parent.mkdir(parents=True, exist_ok=True)
    mark = MARK.as_posix()
    for name in sorted(files, key=lambda name: name != mark):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        staging.write_bytes(files[name])
        staging.replace(root / name)
    return sorted(changed)
