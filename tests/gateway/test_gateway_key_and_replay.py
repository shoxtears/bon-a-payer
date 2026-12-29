import json
import os
from pathlib import Path

import anthropic
import httpx
import pytest
from gateway_fakes import (
    HAIKU,
    SENTINEL_KEY,
    FakeUpstream,
    Reply,
    StartGateway,
    json_reply,
    message,
    stream_events,
)

from services.gateway.__main__ import main
from services.gateway.app import Settings, create_app
from spikes.agent_sdk.agent_call import child_env

BODY: dict[str, object] = {
    "model": HAIKU,
    "max_tokens": 100,
    "messages": [{"role": "user", "content": "hello"}],
}


def test_key_absent_from_sdk_environment(tmp_path: Path, key_file: Path) -> None:
    create_app(
        Settings(
            mode="live",
            ledger=tmp_path / "l.sqlite3",
            recordings=tmp_path,
            key_file=key_file,
        )
    )
    assert SENTINEL_KEY not in os.environ.values()

    parent = {
        "PATH": "/usr/bin",
        "ANTHROPIC_API_KEY": SENTINEL_KEY,
        "ANTHROPIC_AUTH_TOKEN": "parent-token",
        "CLAUDECODE": "1",
        "CLAUDE_CODE_OAUTH_TOKEN": "parent-oauth",
        "BAP_KEY_FILE": str(key_file),
        "HOME": "/Users/somebody",
    }
    env = child_env(parent, tmp_path, "http://127.0.0.1:8202")

    assert SENTINEL_KEY not in env.values()
    assert not {"parent-token", "parent-oauth", str(key_file), "/Users/somebody"} & set(
        env.values()
    )
    assert env["ANTHROPIC_API_KEY"] == "dummy-key"
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8202"
    assert env["PATH"] == "/usr/bin"
    assert not {"CLAUDECODE", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN"} & set(env)


@pytest.mark.parametrize("mode", ["live", "record"])
def test_no_key_file_is_assumed(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    monkeypatch.setenv("BAP_GATEWAY_MODE", mode)
    monkeypatch.delenv("BAP_KEY_FILE", raising=False)
    with pytest.raises(SystemExit, match="BAP_KEY_FILE"):
        main()


def test_auth_headers_are_replaced(upstream: FakeUpstream, start_gateway: StartGateway) -> None:
    gateway = start_gateway()

    gateway.post(
        BODY,
        headers={
            "x-api-key": "caller-key",
            "authorization": "Bearer caller-token",
            "cookie": "a=b",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "some-beta",
        },
    )

    sent = upstream.seen[0].headers
    assert sent["x-api-key"] == SENTINEL_KEY
    assert "authorization" not in sent
    assert "cookie" not in sent
    assert sent["anthropic-version"] == "2023-06-01"
    assert sent["anthropic-beta"] == "some-beta"


def test_key_never_appears_in_logs_or_recordings(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    gateway = start_gateway("record")
    assert gateway.post(BODY).status_code == 200
    upstream.respond = lambda _: json_reply({"type": "error"}, status=500)
    assert gateway.post(BODY | {"max_tokens": 7}).status_code == 500
    upstream.respond = lambda _: Reply(body=b"not json")
    assert gateway.post(BODY | {"max_tokens": 8}).status_code == 200

    log = gateway.stop()

    written = [p.read_bytes() for p in gateway.recordings.rglob("*.json")]
    assert written
    for content in [*written, log.encode(), gateway.ledger.read_bytes()]:
        assert SENTINEL_KEY.encode() not in content


def test_replay_needs_no_key(
    upstream: FakeUpstream, start_gateway: StartGateway, key_file: Path
) -> None:
    recorder = start_gateway("record")
    first = recorder.post(BODY | {"metadata": {"user_id": "someone"}}).json()
    assert recorder.post(BODY).json() == first  # second call answered from the recording
    assert len(upstream.seen) == 1
    recorder.stop()
    key_file.unlink()

    replay = start_gateway("replay")

    assert replay.post(BODY).json() == first
    client = anthropic.Anthropic(base_url=replay.url, api_key="dummy")
    with client.messages.stream(
        model=HAIKU, max_tokens=100, messages=[{"role": "user", "content": "hello"}]
    ) as stream:
        assert stream.get_final_message().model_dump(exclude_unset=True)["content"] == [
            {"type": "text", "text": "ok"}
        ]
    missing = replay.post(BODY | {"max_tokens": 101})
    assert missing.status_code == 404
    assert missing.json()["error"]["type"] == "not_found_error"
    assert len(upstream.seen) == 1
    [recording] = list(replay.recordings.rglob("*.json"))
    assert "someone" not in recording.read_text()
    assert json.loads(recording.read_text())["request"] == BODY


def test_samples_are_recorded_separately(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    gateway = start_gateway("record")

    gateway.post(BODY)
    upstream.respond = lambda _: json_reply(message(text="other"))
    second = gateway.post(BODY, headers={"x-bap-sample": "1"}).json()

    assert second["content"][0]["text"] == "other"
    assert gateway.post(BODY).json()["content"][0]["text"] == "ok"
    assert len(upstream.seen) == 2


def test_recorded_stream_replays_every_block(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    content = [
        {"type": "thinking", "thinking": "hmm", "signature": "c2ln"},
        {"type": "text", "text": "Calling."},
        {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"code": "A-1"}},
    ]
    upstream.respond = lambda _: json_reply(
        message() | {"content": content, "stop_reason": "tool_use"}
    )
    start_gateway("record").post(BODY)
    gateway = start_gateway("replay")
    client = anthropic.Anthropic(base_url=gateway.url, api_key="dummy")

    with client.messages.stream(
        model=HAIKU, max_tokens=100, messages=[{"role": "user", "content": "hello"}]
    ) as stream:
        final = stream.get_final_message()

    assert [b.model_dump(exclude_unset=True) for b in final.content] == content
    assert final.stop_reason == "tool_use"
    assert final.usage.output_tokens == 500


def test_recorded_stream_replays_as_a_message(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    upstream.respond = lambda _: Reply(chunks=stream_events(5, 3))
    recorder = start_gateway("record")
    with httpx.stream("POST", f"{recorder.url}/v1/messages", json=BODY | {"stream": True}) as r:
        r.read()

    replayed = start_gateway("replay").post(BODY).json()

    assert replayed["content"] == [{"type": "text", "text": "ok"}]
    assert replayed["usage"] == {"input_tokens": 5, "output_tokens": 3}


@pytest.mark.parametrize("upstream_url", ["http://example.com", "https://api.example.com"])
def test_key_only_goes_to_anthropic_or_loopback(
    tmp_path: Path, key_file: Path, upstream_url: str
) -> None:
    with pytest.raises(ValueError, match="upstream"):
        create_app(
            Settings(
                mode="live",
                ledger=tmp_path / "l.sqlite3",
                recordings=tmp_path,
                key_file=key_file,
                upstream=upstream_url,
            )
        )


def test_no_traceparent_goes_upstream_with_telemetry_on(
    upstream: FakeUpstream, start_gateway: StartGateway
) -> None:
    """Nothing listens on the collector's port: the gateway starts its telemetry all the same."""
    gateway = start_gateway(OTEL_EXPORTER_OTLP_ENDPOINT="http://127.0.0.1:1")
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"

    httpx.post(
        f"{gateway.url}/v1/messages",
        json={"model": HAIKU, "max_tokens": 10, "messages": [{"role": "user", "content": "a"}]},
        headers={"traceparent": traceparent},
    ).raise_for_status()

    [seen] = upstream.seen
    assert "traceparent" not in seen.headers
