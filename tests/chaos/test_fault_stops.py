"""The full run holds a lock that others wait for, and needs a Temporal that can die."""

import asyncio
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from chaos import __main__ as main
from chaos import runner
from chaos.judge import Outcome
from chaos.lane import ROOT
from chaos.matrix import Group
from chaos.settings import TEMPORAL


def test_a_taken_lock_is_tried_every_ten_seconds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "heavy.lock"
    lock.mkdir()
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        if len(waited) == 2:
            lock.rmdir()

    monkeypatch.setattr(main, "LOCK", lock)
    monkeypatch.setattr(main.time, "sleep", sleep)
    with main.heavy_lock():
        assert (lock / "owner").read_text() == "bon-a-payer"
    assert waited == [10, 10]
    assert not lock.exists()


def test_the_lock_is_released_when_the_run_is_terminated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "heavy.lock"
    monkeypatch.setattr(main, "LOCK", lock)
    before = {number: signal.getsignal(number) for number in main.STOPS}
    try:
        main.stop_on_signals()
        with pytest.raises(KeyboardInterrupt), main.heavy_lock():
            os.kill(os.getpid(), signal.SIGTERM)
        assert not lock.exists()
    finally:
        for number, handler in before.items():
            signal.signal(number, handler)


@pytest.mark.parametrize("shared", [None, "/somewhere/shared.lock"])
def test_the_lock_is_in_the_checkout_unless_the_environment_names_one(shared: str | None) -> None:
    env = {name: value for name, value in os.environ.items() if name != "BAP_HEAVY_LOCK"}
    if shared:
        env["BAP_HEAVY_LOCK"] = shared
    command = [sys.executable, "-c", "from chaos.__main__ import LOCK; print(LOCK)"]
    out = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, check=True)  # noqa: S603
    assert out.stdout.strip() == (shared or str(ROOT / "var/heavy.lock"))


@pytest.mark.parametrize("flag", [[], ["--lock"]])
def test_a_part_takes_the_lock_only_when_asked(
    flag: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = tmp_path / "not/yet/there/heavy.lock"
    held: list[bool] = []

    async def run(*_: object) -> runner.Measured:
        held.append(lock.exists())
        return runner.Measured()

    monkeypatch.setattr(main, "LOCK", lock)
    monkeypatch.setattr(main, "stop_on_signals", lambda: None)
    monkeypatch.setattr(runner, "run", run)
    argv = ["chaos", "run", "--cells", "none", "--results", str(tmp_path / "r.jsonl")]
    monkeypatch.setattr(sys, "argv", [*argv, "--out", str(tmp_path / "out.json"), *flag])

    main.main()

    assert held == [bool(flag)]
    assert not lock.exists()


class Relay:
    """Stands between the harness and Temporal, and can be cut."""

    def __init__(self) -> None:
        self.port = 0
        self.server: asyncio.Server | None = None
        self.writers: set[asyncio.StreamWriter] = set()

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", self.port)
        self.port = self.server.sockets[0].getsockname()[1]

    async def cut(self) -> None:
        assert self.server is not None
        self.server.close()
        for writer in self.writers:
            writer.close()
        self.writers.clear()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        host, port = TEMPORAL.split(":")
        upstream_reader, upstream_writer = await asyncio.open_connection(host, int(port))
        self.writers |= {writer, upstream_writer}

        async def pipe(source: asyncio.StreamReader, target: asyncio.StreamWriter) -> None:
            try:
                while data := await source.read(65536):
                    target.write(data)
                    await target.drain()
            except OSError:
                pass
            finally:
                target.close()

        await asyncio.gather(pipe(reader, upstream_writer), pipe(upstream_reader, writer))


@pytest.mark.chaos
async def test_a_temporal_that_goes_away_gives_no_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = Relay()
    await relay.start()
    monkeypatch.setattr(runner, "TEMPORAL", f"127.0.0.1:{relay.port}")
    todo = runner.jobs(
        dict.fromkeys(Group, 1), ["single/dispatch:before_send/late_beyond"], ["workflow"]
    )
    results = tmp_path / "runs.jsonl"
    running = asyncio.create_task(runner.run(todo, 1, results, runner.fingerprint()))
    await asyncio.sleep(6)
    await relay.cut()
    await asyncio.sleep(10)
    assert not runner.finished(results, runner.fingerprint())
    await relay.start()

    measured = await running
    await relay.cut()

    assert measured.repeated >= 1
    assert measured.errors == 0
    assert not measured.gave_up
    [record] = runner.finished(results, runner.fingerprint()).values()
    assert record["outcome"] == Outcome.UNRESOLVED
    assert not record["stuck"]


@pytest.mark.chaos
async def test_a_temporal_that_stays_away_ends_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relay = Relay()
    await relay.start()
    monkeypatch.setattr(runner, "TEMPORAL", f"127.0.0.1:{relay.port}")
    monkeypatch.setattr(runner, "GIVE_UP_AFTER", 8.0)
    todo = runner.jobs(
        dict.fromkeys(Group, 1), ["single/dispatch:before_send/late_beyond"], ["workflow"]
    )
    results = tmp_path / "runs.jsonl"
    running = asyncio.create_task(runner.run(todo, 1, results, runner.fingerprint()))
    await asyncio.sleep(6)
    await relay.cut()

    async with asyncio.timeout(90):
        measured = await running

    assert measured.gave_up
    assert not runner.finished(results, runner.fingerprint())
