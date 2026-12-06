#!/usr/bin/env python3
"""Restart the single supervised WAG driver; never launch an orphan loop."""
from __future__ import annotations

import argparse
import fcntl
import importlib.util
import json
import os
import socket
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

UNIT = "bh-wag-thread-driver.service"


def systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                          text=True, timeout=60, check=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--reason", default="")
    args = parser.parse_args()
    root = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[2])).resolve()
    host = socket.gethostname().split(".")[0]
    policy = root / ".bh/config/wag-control-active-host"
    if policy.is_symlink() or not policy.is_file() or policy.read_text().strip() != host:
        print(json.dumps({"ok": False, "state": "WAG_RESTART_REFUSED", "reason": "control-host-policy"}))
        return 2
    unit_path = Path.home() / ".config/systemd/user" / UNIT
    probe = systemctl("show", UNIT, "--property=LoadState,FragmentPath")
    binding = dict(line.split("=", 1) for line in probe.stdout.splitlines() if "=" in line)
    if probe.returncode or binding.get("LoadState") != "loaded":
        print(json.dumps({"ok": False, "state": "WAG_UNIT_NOT_INSTALLED", "unit": UNIT}))
        return 2
    if binding.get("FragmentPath") != str(unit_path):
        print(json.dumps({"ok": False, "state": "WAG_UNIT_BINDING_REFUSED", "unit": UNIT}))
        return 2
    if args.dry_run:
        print(json.dumps({"ok": True, "state": "DRY_RUN", "unit": UNIT,
                          "action": "systemctl --user restart", "effects": False}))
        return 0
    if not args.reason:
        parser.error("--reason is required for a restart")
    lock_path = root / f".bh/sentinel-state/wag-standalone-restart.{host}.lock"
    with lock_path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"ok": False, "state": "WAG_RESTART_REFUSED", "reason": "concurrent-restart"}))
            return 2
        source = root / ".bh/scripts/wag-control.py"
        spec = importlib.util.spec_from_file_location("wag_restart_control", source)
        if spec is None or spec.loader is None:
            raise ValueError("WAG_CONTROL_SOURCE_UNAVAILABLE")
        control = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(control)
        if not callable(getattr(control, "status", None)):
            raise ValueError("WAG_CONTROL_STATUS_UNAVAILABLE")
        # Recheck the same authority and loaded fragment under the original lock.
        probe = systemctl("show", UNIT, "--property=LoadState,FragmentPath,MainPID")
        binding = dict(line.split("=", 1) for line in probe.stdout.splitlines() if "=" in line)
        if (policy.is_symlink() or not policy.is_file() or policy.read_text().strip() != host
                or probe.returncode or binding.get("LoadState") != "loaded"
                or binding.get("FragmentPath") != str(unit_path)):
            print(json.dumps({"ok": False, "state": "WAG_RESTART_REFUSED",
                              "reason": "authority-or-unit-changed", "service": binding}))
            return 2
        previous_pid = binding.get("MainPID", "0")
        started = time.monotonic()
        requested_at = time.time()
        restart_error = None
        try:
            result = systemctl("restart", UNIT)
            restart_rc = result.returncode
        except subprocess.TimeoutExpired as exc:
            # The request may have landed. Observe once; never retry or kill it.
            restart_rc = None
            restart_error = {"cause": type(exc).__name__, "timeout_seconds": exc.timeout}
        deadline = time.monotonic() + 20
        verified_pid = None
        verified_since = None
        while True:
            observation_error = None
            try:
                observed = systemctl("show", UNIT,
                                     "--property=LoadState,ActiveState,MainPID,SubState,NRestarts,FragmentPath")
                properties = dict(line.split("=", 1) for line in observed.stdout.splitlines() if "=" in line)
                observed_rc = observed.returncode
            except (OSError, subprocess.TimeoutExpired) as exc:
                properties, observed_rc = {}, None
                observation_error = type(exc).__name__
            try:
                current = control.status(root)
                if not isinstance(current, dict):
                    raise ValueError("WAG_CONTROL_STATUS_INVALID")
                driver = current.get("driver", {})
                if not isinstance(driver, dict):
                    raise ValueError("WAG_CONTROL_DRIVER_INVALID")
                control_error = None
            except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
                current, driver = {}, {"state": "unknown"}
                control_error = type(exc).__name__
            try:
                authorized = (not policy.is_symlink() and policy.is_file()
                              and policy.read_text().strip() == host)
            except OSError:
                authorized = False
            pid = driver.get("pid")
            identity_ok = (observed_rc == 0 and authorized
                           and properties.get("LoadState") == "loaded"
                           and properties.get("ActiveState") == "active"
                           and properties.get("FragmentPath") == str(unit_path)
                           and current.get("ok") is True and current.get("host") == host
                           and current.get("control_host_authorized") is True
                           and driver.get("state") == "up" and type(pid) is int and pid > 0
                           and str(pid) == properties.get("MainPID") and str(pid) != previous_pid)
            if not identity_ok:
                verified_pid, verified_since = None, None
            elif verified_pid != pid:
                # A post-request tick must also postdate positive new-unit identity.
                # This excludes a final old-driver tick completed during unit stop.
                verified_pid, verified_since = pid, time.time()
            heartbeat, tick = {}, {}
            heartbeat_error = tick_error = None
            try:
                heartbeat = json.loads((root / ".bh/sentinel-state/wag-standalone-tick-loop.json").read_text())
                if not isinstance(heartbeat, dict):
                    raise ValueError("WAG_DRIVER_RECEIPT_INVALID")
            except (OSError, ValueError, TypeError) as exc:
                heartbeat, heartbeat_error = {}, type(exc).__name__
            try:
                tick = json.loads((root / ".bh/sentinel-state/workbench-autonomic-governor.json").read_text())
                if not isinstance(tick, dict):
                    raise ValueError("WAG_COMPLETED_TICK_INVALID")
                generated = datetime.fromisoformat(tick["generated_at"].replace("Z", "+00:00"))
                if generated.tzinfo is None:
                    raise ValueError("WAG_COMPLETED_TICK_TIMEZONE_MISSING")
                generated_at = generated.timestamp()
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
                generated_at, tick_error = None, type(exc).__name__
            now = time.time()
            epoch, interval = heartbeat.get("epoch"), heartbeat.get("interval")
            heartbeat_ok = (identity_ok and heartbeat.get("schema") == "bh/wag-thread-driver/v1"
                            and heartbeat.get("host") == host and heartbeat.get("command") == "wag.sh tick"
                            and heartbeat.get("status") == "running" and type(heartbeat.get("pid")) is int
                            and heartbeat.get("pid") == pid and type(interval) is int and 1 <= interval <= 60
                            and type(epoch) in (int, float) and epoch > requested_at
                            and 0 <= now - epoch <= 3 * interval)
            tick_ok = (identity_ok and tick_error is None
                       and tick.get("schema") == "bh/wag-thread-countdown/v1" and tick.get("ok") is True
                       and tick.get("host") == host and bool(current.get("cluster"))
                       and tick.get("cluster") == current.get("cluster")
                       and generated_at > requested_at and generated_at > verified_since
                       and 0 <= now - generated_at <= 20)
            ok = restart_rc == 0 and heartbeat_ok and tick_ok
            verification_timed_out = time.monotonic() >= deadline
            if ok or restart_rc != 0 or verification_timed_out:
                break
            time.sleep(0.5)
        receipt = {"ts": datetime.now(timezone.utc).isoformat(), "action": "restart", "unit": UNIT,
                   "ok": ok, "reason": args.reason, "rc": restart_rc, "driver": driver,
                   "state": ("WAG_RESTART_CONFIRMED" if ok else
                             "WAG_RESTART_RESULT_UNKNOWN" if restart_error else "WAG_RESTART_UNCONFIRMED"),
                   "requested_at_epoch": requested_at, "previous_pid": previous_pid,
                   "verified_pid_observed_at_epoch": verified_since,
                   "restart_error": restart_error, "verification_timed_out": verification_timed_out,
                   "service_observation_rc": observed_rc, "service_observation_error": observation_error,
                   "control_error": control_error, "control_host_authorized": authorized,
                   "driver_receipt": heartbeat, "driver_receipt_error": heartbeat_error,
                   "driver_receipt_fresh": heartbeat_ok,
                   "completed_tick": {key: tick.get(key) for key in ("schema", "host", "cluster", "ok", "generated_at")},
                   "completed_tick_error": tick_error, "completed_tick_fresh_after_request": tick_ok,
                   "elapsed_seconds": round(time.monotonic() - started, 3), "service": properties}
        audit = root / ".bh/sentinel-log/wag-standalone-restart.jsonl"
        with audit.open("a", encoding="utf-8") as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            stream.write(json.dumps(receipt, ensure_ascii=False) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
        print(json.dumps(receipt, ensure_ascii=False))
        return 0 if ok else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print(json.dumps({"ok": False, "state": "WAG_RESTART_FAILED", "reason": type(exc).__name__}))
        raise SystemExit(1)
