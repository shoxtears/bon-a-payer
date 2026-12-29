"""A test that hangs is ended and named, wherever it hangs."""

import asyncio
import time

import pytest

from tests.conftest import limited


def test_a_coroutine_that_waits_for_nothing_is_ended() -> None:
    async def hang() -> None:
        await asyncio.Event().wait()

    with pytest.raises(pytest.fail.Exception, match=r"did not end within 0\.2 s"), limited(0.2):
        asyncio.run(hang())


def test_a_thread_that_blocks_is_ended() -> None:
    with pytest.raises(pytest.fail.Exception, match="did not end"), limited(0.2):
        time.sleep(5)
