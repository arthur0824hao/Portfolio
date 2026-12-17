from __future__ import annotations

import threading
import time
from pathlib import Path
import sys

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from resilient_provider import (BackgroundProvider, filtered_seat_snapshot,
                                read_isolated_hosts)


def _fixture_slot_hosts() -> dict[str, str]:
    """Build a deterministic host fixture from the roster SSoT, not a copied seat list."""
    work = Path(__file__).resolve().parents[4]
    data = yaml.safe_load((work / ".bh/config/agent-slots.yaml").read_text(encoding="utf-8")) or {}
    slots = data.get("slots", {}) if isinstance(data, dict) else {}
    names = []
    for value in slots.values() if isinstance(slots, dict) else ():
        if not isinstance(value, dict):
            continue
        name = str(value.get("current", "")).strip().lower()
        if name and name not in names:
            names.append(name)
    if len(names) < 3:
        raise AssertionError("fixture requires at least three roster seats")
    # The test needs two seats on the observer host and one on an isolated host; assigning by
    # deterministic roster order keeps that behavior while allowing seat identities to change.
    return {names[0]: "node-c", names[1]: "node-c", names[2]: "node-x"}


def _wait_until(predicate, timeout: float = 1.5) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition did not become true")


def test_first_read_is_nonblocking_and_single_flight() -> None:
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def loader():
        calls.append(1)
        entered.set()
        release.wait(1)
        return {"value": "fresh"}

    provider = BackgroundProvider("slow", loader, {"value": "initial"}, refresh_interval=1)
    started = time.monotonic()
    first = provider.get(max_age=0.1)
    for _ in range(8):
        provider.get(max_age=0.1)
    assert time.monotonic() - started < 0.2
    assert first["value"] == "initial"
    assert first["_provider"]["state"] == "warming"
    assert entered.wait(0.5)
    assert len(calls) == 1
    release.set()
    _wait_until(lambda: provider.get(max_age=5)["value"] == "fresh")


def test_slow_refresh_keeps_trusted_snapshot_until_age_limit() -> None:
    now = [100.0]
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def loader():
        calls.append(1)
        if len(calls) == 2:
            entered.set()
            release.wait(1)
        return {"state": f"sample-{len(calls)}"}

    provider = BackgroundProvider(
        "age", loader, {"state": "not-sampled"}, refresh_interval=20,
        clock=lambda: now[0],
    )
    provider.get(max_age=60)
    _wait_until(lambda: provider.get(max_age=60)["state"] == "sample-1")
    now[0] = 125.0
    refreshing = provider.get(max_age=60)
    assert entered.wait(0.5)
    assert refreshing["state"] == "sample-1"
    assert refreshing["_provider"]["stale"] is False
    assert refreshing["_provider"]["state"] == "refreshing"
    now[0] = 165.0
    expired = provider.get(max_age=60)
    assert expired["_provider"]["stale"] is True
    assert expired["_provider"]["state"] == "refreshing-stale"
    release.set()
    _wait_until(lambda: provider.get(max_age=60)["state"] == "sample-2")
    assert len(calls) == 2


def test_failure_preserves_snapshot_and_opens_circuit() -> None:
    calls = []

    def loader():
        calls.append(1)
        raise RuntimeError("remote unavailable")

    provider = BackgroundProvider(
        "failed", loader, {"value": "last-known"},
        refresh_interval=0.1, failure_cooldown=5,
    )
    provider.get(max_age=0.1)
    _wait_until(lambda: provider.get(max_age=0.1)["_provider"]["state"] == "circuit-open")
    value = provider.get(max_age=0.1)
    assert value["value"] == "last-known"
    assert value["_provider"]["consecutive_failures"] == 1
    assert "remote unavailable" in value["_provider"]["last_error"]
    assert len(calls) == 1


def test_isolated_host_is_never_passed_to_loader(tmp_path: Path) -> None:
    state = tmp_path / "isolation.json"
    state.write_text('{"hosts":{"node-x":{"isolated":true}}}', encoding="utf-8")
    calls = []

    def loader(agents):
        calls.append(list(agents or []))
        return {
            "ok": True,
            "agents": [{"ok": True, "agent": name, "runtime_host": "node-c"} for name in agents],
        }

    configured = _fixture_slot_hosts()
    value = filtered_seat_snapshot(loader, configured, "node-c", read_isolated_hosts(state))
    expected = [name for name, host in configured.items() if host == "node-c"]
    assert calls == [expected]
    isolated_name = next(name for name, host in configured.items() if host == "node-x")
    isolated = next(row for row in value["agents"] if row["agent"] == isolated_name)
    assert isolated["state"] == "host-isolated"
    assert isolated["host_reachable"] is False
    assert value["isolated_hosts"] == ["node-x"]


def test_unisolated_roster_never_expands_to_unfiltered_fleet() -> None:
    configured = _fixture_slot_hosts()
    calls = []

    def loader(agents):
        calls.append(agents)
        names = agents if agents is not None else [*configured, "out-of-roster-fleet"]
        return {"ok": True, "agents": [{"agent": name} for name in names]}

    value = filtered_seat_snapshot(loader, configured, "node-c", set())
    assert calls == [list(configured)]
    assert {row["agent"] for row in value["agents"]} == set(configured)


def test_all_isolated_hosts_never_degrade_to_unfiltered_snapshot() -> None:
    calls = []

    def loader(agents):
        calls.append(agents)
        raise AssertionError("an all-isolated snapshot must not invoke the provider")

    names = list(_fixture_slot_hosts())[:2]
    configured = {name: "node-x" for name in names}
    value = filtered_seat_snapshot(loader, configured, "node-c", {"node-x"})

    assert calls == []
    assert value["isolated_hosts"] == ["node-x"]
    assert {row["agent"] for row in value["agents"]} == set(names)
    assert {row["state"] for row in value["agents"]} == {"host-isolated"}
    assert value["ok"] is False


def test_stale_entry_is_not_effective_until_host_is_reintroduced(tmp_path: Path) -> None:
    state = tmp_path / "provider-isolation.json"
    state.write_text(
        '{"hosts":{"node-x":{"isolated":true}}}', encoding="utf-8"
    )
    assert read_isolated_hosts(state, configured_hosts={"node-c"}) == set()
    # Reintroduction preserves the deny-only isolation policy.  It does
    # not grant authorization or require a state-file rewrite.
    assert read_isolated_hosts(
        state, configured_hosts={"node-c", "node-x"}
    ) == {"node-x"}
