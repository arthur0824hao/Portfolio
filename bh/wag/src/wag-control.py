#!/usr/bin/env python3
"""Canonical Thread WAG control. Prime declares payload; Arthur controls auto.

Controls never bypass Thread/readiness gates or clear submission no-replay fences.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ControlError(RuntimeError):
    pass


import importlib.util

_governor_path = Path(__file__).resolve().parents[1] / "Workbench/wag-lib/thread-governor.py"
_spec = importlib.util.spec_from_file_location("wag_thread_governor", _governor_path)
governor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(governor)
_coverage_spec = importlib.util.spec_from_file_location(
    "husk_wake_coverage", _governor_path.with_name("husk_wake_coverage.py"))
_coverage = importlib.util.module_from_spec(_coverage_spec)
_coverage_spec.loader.exec_module(_coverage)


def _paths(root: Path) -> tuple[Path, Path, Path]:
    state_dir = root / ".bh/sentinel-state"
    return state_dir, state_dir / "wag-block.json", root / ".bh/sentinel-log/wag-control.jsonl"




def _read_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def _atomic_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def _audit(root: Path, action: str, actor: str, **payload: Any) -> None:
    _, _, audit = _paths(root)
    audit.parent.mkdir(parents=True, exist_ok=True)
    event = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "wag-control",
        "action": action,
        "actor": actor,
        **payload,
    }
    with audit.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _driver_status(root: Path, host: str) -> dict[str, Any]:
    """A missing/foreign/untrusted receipt is never permission for unattended restart."""
    unknown = {"state": "unknown"}
    try:
        receipt = governor.read_json(root / ".bh/sentinel-state/wag-standalone-tick-loop.json")
        pid = receipt.get("pid")
        if (receipt.get("schema") != "bh/wag-thread-driver/v1" or receipt.get("host") != host
                or receipt.get("command") != "wag.sh tick" or type(pid) is not int or pid <= 0):
            return unknown
        if receipt.get("status") != "running":
            return {"state": "stopped", "pid": pid}
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return {"state": "down", "pid": pid}
        result = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], text=True,
                                capture_output=True, timeout=3, check=False)
        if result.returncode != 0:
            return unknown
        expected = f"python3 {root / '.bh/scripts/wag-driver.py'}"
        return {"state": "up" if result.stdout.strip() == expected else "foreign-process", "pid": pid}
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
        return unknown


def status(root: Path) -> dict[str, Any]:
    state_dir, block_path, audit = _paths(root)
    try:
        state = governor.read_json(block_path)
    except (OSError, ValueError, TypeError) as exc:
        raise ControlError("WAG_CONTROL_STATE_UNTRUSTED") from exc
    host, cluster, spec, recipients = governor.local_scope(root)
    policy_error = ""
    try:
        policy = governor.load_policy(root, cluster, spec, recipients)
    except (OSError, ValueError, TypeError) as exc:
        policy, policy_error = {}, str(exc)
    countdowns = _read_state(state_dir / "wag-thread" / host / "countdowns.json")
    return {
        "ok": True, "auto": not bool(state.get("blocked", False)),
        "blocked": bool(state.get("blocked", False)),
        "agents": state.get("agents", {}) or {},
        "resume_after_ts": int(state.get("resume_after_ts", 0) or 0),
        "countdown_seconds": 60, "countdown_files": len(countdowns.get("agents", {})),
        "thread_countdowns": countdowns.get("agents", {}),
        "cluster": cluster, "host": host, "prime_identity": spec["prime_identity"],
        "prime_policy": policy, "prime_policy_state": "authorized" if policy else "awaiting-Prime",
        "prime_policy_error": policy_error,
        "control_host_authorized": governor.host_authorized(root, host),
        "driver": _driver_status(root, host),
        "audit_path": str(audit),
    }


def set_auto(root: Path, enabled: bool, actor: str, agent: str | None = None) -> dict[str, Any]:
    host, _, _, recipients = governor.local_scope(root)
    if agent is not None:
        agent = agent.strip().lower()
        if agent not in recipients:
            raise ControlError("CURRENT_LOCAL_RECIPIENT_REQUIRED")
    state_dir, block_path, _ = _paths(root)
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "wag-control.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        state = governor.read_json(block_path)
        agents = state.setdefault("agents", {})
        resumes = state.setdefault("agents_resume", {})
        if agent is None:
            reset_arm = not enabled
            state["blocked"] = not enabled
            state["resume_after_ts"] = 0
        else:
            reset_arm = (not enabled or bool(agents.get(agent))
                         or int(resumes.get(agent, 0) or 0) > int(datetime.now(timezone.utc).timestamp()))
            if enabled:
                agents.pop(agent, None)
            else:
                agents[agent] = True
            resumes.pop(agent, None)
        state["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        state["note"] = "WAG canonical Thread auto control"
        _atomic_json(block_path, state)
    if reset_arm:
        directory = state_dir / "wag-thread" / host
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "tick.lock").open("a") as tick_lock:
            fcntl.flock(tick_lock, fcntl.LOCK_EX)
            path = directory / "countdowns.json"
            countdowns = governor.read_json(path)
            for name, row in countdowns.get("agents", {}).items():
                if name not in recipients or (agent is not None and name != agent):
                    continue
                row.pop("armed_at", None)
                row["next_seconds"] = -1
                row["delivery"] = "countdown-reset" if enabled else "blocked-by-toggle"
            _atomic_json(path, countdowns)
    action = ("seat-on" if enabled else "seat-off") if agent is not None else ("auto-on" if enabled else "auto-off")
    _audit(root, action, actor, auto=enabled, recipient=agent)
    return {**status(root), "action": action, "target": agent, "seat_auto": enabled if agent is not None else None}


def prime_policy(root: Path, actor: str, cluster: str, path: Path) -> dict[str, Any]:
    """Local actor binding + durable audit, same trust boundary as other controls.

    This is not a cryptographic principal: BH_AGENT is the existing local caller
    contract. Never accept an envelope/--actor claim in place of that binding.
    """
    host, own_cluster, spec, recipients = governor.local_scope(root)
    expected = spec["prime_identity"].rsplit(".prime.", 1)[-1]
    if (cluster != own_cluster or host != spec["prime_host"]
            or actor != expected or os.environ.get("BH_AGENT") != expected):
        raise ControlError("PRIME_LOCAL_ACTOR_REQUIRED")
    try:
        value = governor.validate_policy(governor.read_json(path), cluster, spec, recipients)
    except (OSError, ValueError, TypeError) as exc:
        raise ControlError(str(exc)) from exc
    state_dir, _, _ = _paths(root)
    state_dir.mkdir(parents=True, exist_ok=True)
    with (state_dir / "wag-control.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _audit(root, "prime-policy", actor, cluster=cluster,
               authorization_ref=value["authorization_ref"], policy=value)
        _atomic_json(governor.policy_path(root, cluster), value)
    return {**status(root), "action": "prime-policy"}


def reset_all(root: Path, actor: str, recipients: list[str] | None = None) -> dict[str, Any]:
    current = status(root)
    if not current["auto"]:
        raise ControlError("auto is paused; enable auto before reset-all")
    host, _, _, local = governor.local_scope(root)
    targets = local if recipients is None else recipients
    if any(name not in local for name in targets):
        raise ControlError("NONLOCAL_OR_FLEET_TARGET")
    state_dir, _, _ = _paths(root)
    local_dir = state_dir / "wag-thread" / host
    local_dir.mkdir(parents=True, exist_ok=True)
    with (local_dir / "tick.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = local_dir / "countdowns.json"
        state = governor.read_json(path)
        for name in targets:
            row = state.get("agents", {}).get(name, {})
            row.pop("armed_at", None)
            row["next_seconds"] = -1
        _atomic_json(path, state)
    _audit(root, "reset-all", actor, recipients=targets, delivery="countdown-reset-no-submit")
    return {**status(root), "action": "reset-all", "recipients": targets,
            "delivery": "countdown-reset-no-submit", "no_replay_fences_preserved": True}


def set_seconds(root: Path, seconds: int, actor: str) -> dict[str, Any]:
    if seconds != 60:
        raise ControlError("THREAD_COUNTDOWN_FIXED_60_BY_ARTHUR")
    _audit(root, "set-seconds", actor, seconds=60)
    return {**status(root), "action": "set-seconds"}


def main() -> int:
    parser = argparse.ArgumentParser(description="WAG.next canonical auto/reset control")
    parser.add_argument("command", choices=("status", "husk-coverage", "auto-on", "auto-off", "seat-on", "seat-off", "reset-all", "set-seconds", "prime-policy", "reconcile-forward"))
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--seconds", type=int, help="Thread countdown is fixed at 60")
    parser.add_argument("--actor", default=os.environ.get("BH_AGENT", "cli"))
    parser.add_argument("--cluster")
    parser.add_argument("--policy-file", type=Path)
    parser.add_argument("--agent")
    parser.add_argument("--reconciliation-file", type=Path,
                        help="Explicit exact forward/source/envelope/state-SHA binding; inspect only")
    args = parser.parse_args()
    root = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
    try:
        if args.command == "husk-coverage":
            result = _coverage.read_husk_wake_coverage(root)
        elif args.command == "status":
            result = status(root)
        elif args.command == "reconcile-forward":
            if args.reconciliation_file is None:
                raise ControlError("reconcile-forward requires --reconciliation-file")
            binding = json.loads(args.reconciliation_file.read_text(encoding="utf-8"))
            result = governor._v2.reconcile_forward(vars(governor), root, binding, args.actor)
        elif args.command == "auto-on":
            result = set_auto(root, True, args.actor)
        elif args.command == "auto-off":
            result = set_auto(root, False, args.actor)
        elif args.command in {"seat-on", "seat-off"}:
            if not args.agent:
                raise ControlError("seat-on/seat-off requires --agent")
            result = set_auto(root, args.command == "seat-on", args.actor, args.agent)
        elif args.command == "prime-policy":
            if not args.cluster or args.policy_file is None:
                raise ControlError("prime-policy requires --cluster and --policy-file")
            result = prime_policy(root, args.actor, args.cluster, args.policy_file)
        elif args.command == "set-seconds":
            if args.seconds is None:
                raise ControlError("set-seconds requires --seconds N")
            result = set_seconds(root, args.seconds, args.actor)
        else:
            result = reset_all(root, args.actor)
    except (ControlError, ValueError, OSError, TypeError, KeyError,
            subprocess.SubprocessError, zipfile.BadZipFile) as exc:
        result = {"ok": False, "error": str(exc)}
        print(json.dumps(result, ensure_ascii=False) if args.json else f"wag-control: {exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
