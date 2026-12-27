"""Files by the SHA-256 of their content, so that Temporal only carries the hash."""

import hashlib
from pathlib import Path


class Documents:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def put(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        self.directory.mkdir(parents=True, exist_ok=True)
        partial = self.directory / f"{digest}.part"
        partial.write_bytes(content)
        partial.replace(self.directory / digest)
        return digest

    def get(self, digest: str) -> bytes:
        """Raise ``FileNotFoundError`` or ``ValueError`` if the content is not what was stored."""
        content = (self.directory / digest).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError(f"document {digest} does not have the content it is named after")
        return content
