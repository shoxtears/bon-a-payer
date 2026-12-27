"""Files by the SHA-256 of their content, so that Temporal only carries the hash."""

import hashlib
from pathlib import Path
from uuid import uuid4


class Documents:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        self.directory.mkdir(parents=True, exist_ok=True)
        # A name of its own: the same file may be stored by several at once.
        partial = self.directory / f"{digest}.{uuid4().hex}.part"
        try:
            partial.write_bytes(content)
            partial.replace(self.directory / digest)
        finally:
            partial.unlink(missing_ok=True)
        return digest

    def get(self, digest: str) -> bytes:
        """Raise ``FileNotFoundError`` or ``ValueError`` if the content is not what was stored."""
        content = (self.directory / digest).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"document {digest} does not have the content it is named after")
        return content
