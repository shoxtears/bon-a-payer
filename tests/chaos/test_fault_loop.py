"""The loop that waits out the promised delay before it looks. No services."""

from datetime import date
from pathlib import Path
from typing import Self

import pytest

from chaos import naive
from chaos.matrix import COMMIT_DELAY


class Erp:
    def __init__(self, done: list[object], found: list[str]) -> None:
        self.done, self.found = done, found

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def search(self, _: str) -> list[str]:
        self.done.append("search")
        return self.found

    async def post(self, _: object) -> None:
        self.done.append("post")


class Request:
    reference = "ref"


@pytest.mark.parametrize("wait", [True, False])
@pytest.mark.parametrize("found", [["E-1"], []])
async def test_the_waiting_loop_waits_before_it_looks(
    wait: bool, found: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done: list[object] = []
    loop = naive.Loop(tmp_path, "", "", search=True, wait=wait)

    async def sleep(seconds: float) -> None:
        done.append(seconds)

    async def read(*_: object) -> Request:
        return Request()

    async def yes(_: str) -> bool:
        return True

    async def nothing(*_: object) -> None:
        pass

    monkeypatch.setattr(naive.asyncio, "sleep", sleep)
    monkeypatch.setattr(naive, "ErpClient", lambda *_, **__: Erp(done, found))
    for name, stand_in in (("read", read), ("_sent_before", yes), ("_execute", nothing)):
        monkeypatch.setattr(loop, name, stand_in)
    loop.probe = nothing

    await loop.attempt("document", date(2026, 12, 2))

    looked = [COMMIT_DELAY, "search"] if wait else ["search"]
    assert done == looked + ([] if found else ["post"])
