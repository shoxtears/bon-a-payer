"""What the rendered chart sets and allows. Needs ``helm``, and no cluster."""

import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).parents[2] / "deploy/helm/bon-a-payer"
ENDPOINT = "OTEL_EXPORTER_OTLP_ENDPOINT"
COLLECTOR = "http://192.0.2.10:4317"
EXPORTING = ["api", "erp", "gateway", "worker"]

pytestmark = pytest.mark.skipif(shutil.which("helm") is None, reason="helm is not installed")


def helm(*sets: str) -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", "bap", str(CHART), "--namespace", "bap"]
    for value in sets:
        command += ["--set", value]
    return subprocess.run(command, capture_output=True, text=True, check=False)  # noqa: S603


def rendered(*sets: str) -> dict[tuple[str, str], Any]:
    done = helm(*sets)
    assert done.returncode == 0, done.stderr
    found = [each for each in yaml.safe_load_all(done.stdout) if each]
    return {(each["kind"], each["metadata"]["name"]): each for each in found}


def containers(objects: dict[tuple[str, str], Any], name: str) -> dict[str, Any]:
    pod = objects["Deployment", name]["spec"]["template"]["spec"]
    return {each["name"]: each for each in pod["containers"]}


def env(objects: dict[tuple[str, str], Any], name: str) -> dict[str, str]:
    found = containers(objects, name)[name]["env"]
    return {each["name"]: each.get("value", "") for each in found}


def test_the_demo_certificate_is_named_where_it_is_read() -> None:
    objects = rendered()
    for name in ("api", "worker"):
        assert env(objects, name)["BAP_CALIBRATION"] == "fixtures/demo/calibration.json"


def test_the_interface_is_on_unless_switched_off() -> None:
    assert set(containers(rendered(), "api")) == {"api", "ui"}
    assert set(containers(rendered("ui.enabled=false"), "api")) == {"api"}


def test_without_an_endpoint_nothing_is_exported_or_allowed() -> None:
    objects = rendered()
    assert all(ENDPOINT not in env(objects, name) for name in EXPORTING)
    assert ("NetworkPolicy", "telemetry-egress") not in objects


def test_an_endpoint_opens_port_4317_of_its_address_and_nothing_more() -> None:
    objects = rendered(f"telemetry.endpoint={COLLECTOR}")
    assert all(env(objects, name)[ENDPOINT] == COLLECTOR for name in EXPORTING)
    policy = objects["NetworkPolicy", "telemetry-egress"]["spec"]
    selected = policy["podSelector"]["matchExpressions"][0]["values"]
    assert sorted(selected) == EXPORTING
    assert policy["egress"] == [
        {
            "to": [{"ipBlock": {"cidr": "192.0.2.10/32"}}],
            "ports": [{"protocol": "TCP", "port": 4317}],
        }
    ]


@pytest.mark.parametrize(
    "endpoint",
    ["http://collector:4317", "http://192.0.2.10:4318", "http://192.0.2.10", "192.0.2.10:4317"],
)
def test_an_endpoint_that_no_rule_can_name_is_refused(endpoint: str) -> None:
    done = helm(f"telemetry.endpoint={endpoint}")
    assert done.returncode != 0
    assert "telemetry.endpoint" in done.stderr


def test_the_wait_of_a_pod_ends_when_the_service_accepts() -> None:
    pod = rendered()["Deployment", "worker"]["spec"]["template"]["spec"]
    (wait,) = pod["initContainers"]
    assert wait["args"] == ["postgres:5432", "temporal:7233"]
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        command = [sys.executable, *wait["command"][1:], f"127.0.0.1:{server.getsockname()[1]}"]
        subprocess.run(command, check=True, timeout=10)  # noqa: S603
