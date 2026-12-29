"""For every test: it ends, and one that hangs is named."""

import signal
from collections.abc import Generator
from contextlib import contextmanager

import pytest

LIMIT = 180.0
"""Seconds for the setup, the call and the teardown, each."""
AGAIN = 5.0
"""The event loop swallows what is raised in a callback, so the alarm rings until it is heard."""


@contextmanager
def limited(seconds: float = LIMIT) -> Generator[None]:
    def ring(*_: object) -> None:
        pytest.fail(f"it did not end within {seconds:g} s")

    before = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, seconds, AGAIN)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, before)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup() -> Generator[None]:
    with limited():
        yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call() -> Generator[None]:
    with limited():
        yield


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown() -> Generator[None]:
    with limited():
        yield
