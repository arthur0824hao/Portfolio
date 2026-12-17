#!/usr/bin/env python3
"""Non-blocking single-flight provider cache for Workbench request paths.

Remote seats, storage and hardware are observations, not prerequisites for the
Workbench control plane.  A request therefore reads the last typed snapshot and
may start one daemon refresh; it never waits for that refresh.  Failures preserve
the last snapshot and open a bounded retry circuit instead of creating one stuck
worker per browser poll.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
import yaml
from typing import Any, Callable


_HOST_RE = re.compile(r"^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?$")
_ISOLATION_SCHEMA = "bh-workbench-provider-isolation/v1"


class BackgroundProvider:
    """Serve last-known state while refreshing one provider in the background."""

    def __init__(
        self,
        name: str,
        loader: Callable[[], dict[str, Any]],
        initial: dict[str, Any],
        *,
        refresh_interval: float = 10.0,
        failure_cooldown: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self._loader = loader
        self._value = copy.deepcopy(initial)
        self._refresh_interval = max(0.1, float(refresh_interval))
        self._failure_cooldown = max(0.1, float(failure_cooldown))
        self._clock = clock
        self._lock = threading.Lock()
        self._inflight = False
        self._last_started = 0.0
        self._last_completed = 0.0
        self._last_success = 0.0
        self._circuit_until = 0.0
        self._consecutive_failures = 0
        self._last_error = ""

    def _refresh(self) -> None:
        try:
            value = self._loader()
            if not isinstance(value, dict):
                raise TypeError(f"{self.name} provider returned non-object")
        except Exception as exc:  # preserve last-known state; expose typed metadata
            now = self._clock()
            with self._lock:
                self._consecutive_failures += 1
                self._last_error = f"{type(exc).__name__}: {exc}"[:400]
                self._circuit_until = now + self._failure_cooldown
                self._last_completed = now
                self._inflight = False
            return

        now = self._clock()
        with self._lock:
            self._value = copy.deepcopy(value)
            self._last_completed = now
            self._last_success = now
            self._circuit_until = 0.0
            self._consecutive_failures = 0
            self._last_error = ""
            self._inflight = False

    def get(self, *, max_age: float | None = None) -> dict[str, Any]:
        """Return immediately; refresh cadence and maximum trusted age differ."""
        now = self._clock()
        age_limit = self._refresh_interval if max_age is None else max(0.1, float(max_age))
        thread: threading.Thread | None = None
        with self._lock:
            age = None if not self._last_success else max(0.0, now - self._last_success)
            stale = age is None or age > age_limit
            refresh_due = age is None or age > self._refresh_interval
            circuit_open = now < self._circuit_until
            if refresh_due and not self._inflight and not circuit_open:
                self._inflight = True
                self._last_started = now
                thread = threading.Thread(
                    target=self._refresh,
                    name=f"wb-provider-{self.name}",
                    daemon=True,
                )

            if circuit_open:
                state = "circuit-open"
            elif self._inflight and self._last_success:
                state = "refreshing-stale" if stale else "refreshing"
            elif self._inflight:
                state = "warming"
            elif stale:
                state = "stale"
            else:
                state = "ready"

            value = copy.deepcopy(self._value)
            value["_provider"] = {
                "name": self.name,
                "state": state,
                "stale": stale,
                "inflight": self._inflight,
                "age_seconds": None if age is None else round(age, 3),
                "consecutive_failures": self._consecutive_failures,
                "last_error": self._last_error,
                "retry_after_seconds": (
                    round(max(0.0, self._circuit_until - now), 3) if circuit_open else 0.0
                ),
            }

        if thread is not None:
            thread.start()
        return value


def read_isolated_hosts(
    path: Path,
    *,
    configured_hosts: set[str] | None = None,
) -> set[str]:
    """Read the operator-controlled provider isolation set.

    This state is deliberately tiny and independent from seat placement.  A
    stale host entry is valid typed policy state, but it is not part of the
    current effective set until the roster contains that host.  If the same
    host is later reintroduced, the deny-only isolation policy is preserved;
    it never silently becomes an authorization grant.  Only an explicit
    Arthur-authorized ``clear`` removes that deny.  Malformed state raises so
    callers retain their last provider snapshot and fail closed on remote
    actions instead of treating uncertainty as an empty policy.
    """
    if not path.exists():
        return set()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TypeError(f"provider isolation state is invalid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise TypeError("provider isolation state must be an object")
    schema = value.get("schema")
    if schema not in (None, _ISOLATION_SCHEMA):
        raise TypeError(f"unsupported provider isolation schema: {schema}")
    hosts = value.get("hosts", {})
    if not isinstance(hosts, dict):
        raise TypeError("provider isolation hosts must be an object")

    isolated: set[str] = set()
    for supplied_host, row in hosts.items():
        host = str(supplied_host).strip().lower()
        if not _HOST_RE.fullmatch(host):
            raise TypeError(f"invalid provider isolation host: {host or '<empty>'}")
        if not isinstance(row, dict) or row.get("isolated") is not True:
            raise TypeError(f"invalid provider isolation entry: {host}")
        isolated.add(host)

    if configured_hosts is None:
        return isolated
    effective_configured = {
        str(host).strip().lower()
        for host in configured_hosts
        if str(host).strip()
    }
    return isolated & effective_configured


def expand_isolated_host_aliases(isolated: set[str], clusters_path: Path) -> set[str]:
    """A physical host's operator deny covers every unique name for its cluster."""
    if not isolated:
        return set()
    try:
        clusters = yaml.safe_load(clusters_path.read_text(encoding="utf-8"))["clusters"]
        owners: dict[str, str] = {}
        aliases: dict[str, set[str]] = {}
        for name, row in clusters.items():
            names = row["host_aliases"]
            if not isinstance(names, list) or not names:
                raise TypeError(f"cluster {name} has no host aliases")
            aliases[name] = set()
            for host in names:
                if not isinstance(host, str) or not _HOST_RE.fullmatch(host):
                    raise TypeError(f"invalid cluster host alias: {host!r}")
                if host in owners and owners[host] != name:
                    raise TypeError(f"ambiguous cluster host alias: {host}")
                owners[host] = name
                aliases[name].add(host)
    except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as exc:
        raise TypeError(f"cluster host aliases unavailable: {exc}") from exc
    expanded = set(isolated)
    for host in isolated:
        if host in owners:
            expanded.update(aliases[owners[host]])
    return expanded


def filtered_seat_snapshot(
    loader: Callable[[list[str] | None], dict[str, Any]],
    slot_hosts: dict[str, str],
    observer_host: str,
    isolated_hosts: set[str],
) -> dict[str, Any]:
    """Collect non-isolated seats and synthesize typed isolated-host rows.

    The key invariant is motor-level: an isolated host's seat name is never
    passed to ``loader``.  This makes the Workbench read surface usable while a
    provider host is known unhealthy without turning browser polling into SSH,
    NFS, or GPU pressure on that host.
    """
    normalized_isolated = {host.strip().lower() for host in isolated_hosts if host.strip()}
    allowed = [
        name
        for name, host in slot_hosts.items()
        if str(host).strip().lower() not in normalized_isolated
    ]

    # The motor treats an empty argument vector as an unfiltered fleet probe.
    # Always pass the configured roster, even when no host is isolated: fleet
    # extensions may live on shared machines outside this Workbench surface.
    if not allowed:
        payload: dict[str, Any] = {"ok": True, "agents": []}
    else:
        payload = loader(allowed)
    if not isinstance(payload, dict):
        raise TypeError("seat provider returned non-object")
    rows = list(payload.get("agents") or [])
    sampled_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    for name, host in slot_hosts.items():
        if str(host).strip().lower() not in normalized_isolated:
            continue
        rows.append({
            "ok": False,
            "agent": name,
            "runtime_host": host,
            "observed_host": observer_host,
            "sampled_at": sampled_at,
            "host_boot_id": "",
            "host_reachable": False,
            "pane": "",
            "pane_present": False,
            "pane_missing": True,
            "state": "host-isolated",
            "runtime_state": "host-isolated",
            "idle": False,
            "action_required": True,
            "reason": "operator-isolated-provider-host",
            "composer_state": "unknown",
            "composer_kind": "unobserved",
            "collapsed_paste_chars": None,
            "composer_fingerprint": "",
            "composer_transaction_match": None,
            "composer_prompt_line_from_bottom": None,
            "pane_output_fingerprint": "",
            "pane_current_command": "",
        })
    payload["agents"] = rows
    payload["ok"] = bool(rows) and all(bool(row.get("ok")) for row in rows)
    payload["observer_host"] = observer_host
    payload["isolated_hosts"] = sorted(normalized_isolated)
    return payload
