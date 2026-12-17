#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3])).resolve()
LATEST = Path(os.environ.get("BH_HEALTH_LATEST", WORK_ROOT / ".bh" / "sentinel-log" / "bh-health" / "latest.json"))


def iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def run_probe(name: str, cmd: list[str], timeout: float = 8.0) -> dict[str, Any]:
    try:
        proc = subprocess.run(cmd, cwd=str(WORK_ROOT), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    except Exception as exc:
        return {"name": name, "state": "RED", "ok": False, "error": f"{type(exc).__name__}:{exc}", "cmd": cmd}
    state = "GREEN" if proc.returncode == 0 else "YELLOW"
    if name in {"cron-coverage", "immune-test-root"}:
        try:
            payload = json.loads(proc.stdout or "{}")
            state = str(payload.get("state") or state)
        except json.JSONDecodeError:
            state = "YELLOW"
    return {
        "name": name,
        "state": state,
        "ok": proc.returncode == 0,
        "rc": proc.returncode,
        "stdout": (proc.stdout or "").strip()[:4000],
        "stderr": (proc.stderr or "").strip()[:2000],
        "cmd": cmd,
    }


def nerve_coverage_probe() -> dict[str, Any]:
    try:
        scripts_dir = WORK_ROOT / ".bh" / "scripts"
        all_scripts = set(p.name for p in scripts_dir.iterdir() if p.suffix in (".sh", ".py") and p.name != "__pycache__")
        registry_path = WORK_ROOT / ".bh" / "registry" / "nerve-registry.yaml"
        if not registry_path.exists():
            return {"name": "nerve-coverage", "state": "YELLOW", "ok": False, "error": "nerve-registry.yaml missing"}
        import yaml as _yaml
        registered = set()
        for e in (_yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}).get("entries", []):
            registered.add(str(e.get("name", "")))
        unregistered = sorted(all_scripts - registered)
        state = "GREEN" if not unregistered else "YELLOW"
        return {"name": "nerve-coverage", "state": state, "ok": True,
                "total": len(all_scripts), "registered": len(registered), "unregistered_count": len(unregistered),
                "unregistered": unregistered[:10]}
    except Exception as exc:
        return {"name": "nerve-coverage", "state": "RED", "ok": False, "error": f"{type(exc).__name__}:{exc}"}


def wag_status_probe() -> dict[str, Any]:
    """Read the same three-tick driver heartbeat as the existing WB health API."""
    import importlib.util

    source = Path(__file__).resolve().parents[1] / "Workbench/website/backend/wag_health.py"
    try:
        spec = importlib.util.spec_from_file_location("wag_driver_health", source)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return {"name": "wag-status", **module.read_driver_health(WORK_ROOT)}
    except (OSError, ImportError, AttributeError) as exc:
        return {"name": "wag-status", "state": "RED", "ok": False,
                "reason": f"DRIVER_HEALTH_UNAVAILABLE:{type(exc).__name__}"}


def immune_status_probe() -> dict[str, Any]:
    """Read the LAST immune-test result (cached ~0.1s), NOT re-run the ~25s suite. bh-status is read every
    session — it cannot pay 25s for a status glance, and re-running the full suite on every read is wasteful
    (the actual re-run is the immune cron's job, HealthAggregateStatusLatencyRepair). Semantics are NOT hidden:
    the real last-known state + failed_count are surfaced, and a stale cache is flagged AND a stale GREEN is
    downgraded to YELLOW — a green that has not been re-verified in hours is not a live green."""
    try:
        proc = subprocess.run(["bash", ".bh/scripts/bh-immune-test-root.sh", "status", "--json"],
                             cwd=str(WORK_ROOT), text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8.0)
        payload = json.loads(proc.stdout or "{}")
    except Exception as exc:
        return {"name": "immune-test-root", "state": "RED", "ok": False, "error": f"{type(exc).__name__}:{exc}"}
    state = str(payload.get("state") or ("GREEN" if not payload.get("failed_count") else "YELLOW"))
    gen = str(payload.get("generated_at") or "")
    note = ""
    try:
        from datetime import datetime, timezone
        age_h = (datetime.now(timezone.utc) - datetime.fromisoformat(gen.replace("Z", "+00:00"))).total_seconds() / 3600
        if age_h > 6:
            note = f"cache {age_h:.0f}h stale — immune re-run overdue"
            if state == "GREEN":
                state = "YELLOW"
    except Exception:
        pass
    return {"name": "immune-test-root", "state": state, "ok": bool(payload),
            "failed_count": payload.get("failed_count"), "generated_at": gen, "cached": True,
            **({"note": note} if note else {})}


def aggregate() -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor
    # ★probes are INDEPENDENT — run concurrently. The immune probe now reads the cached last result (see
    #  immune_status_probe) instead of re-running the ~25s suite; combined with parallelism this takes
    #  bh-health-aggregate from ~26s (the systemic bh-status latency) to a few seconds.
    thunks = [
        lambda: run_probe("memory", ["bash", ".bh/scripts/bh-memory.sh", "status"], timeout=5.0),
        lambda: run_probe("cron-coverage", ["bash", ".bh/scripts/bh-cron-coverage.sh", "refresh", "--json"], timeout=8.0),
        wag_status_probe,
        immune_status_probe,
        nerve_coverage_probe,
    ]
    with ThreadPoolExecutor(max_workers=len(thunks)) as ex:
        probes = list(ex.map(lambda t: t(), thunks))
    if any(probe["state"] == "RED" for probe in probes):
        state = "RED"
    elif any(probe["state"] == "YELLOW" for probe in probes):
        state = "YELLOW"
    else:
        state = "GREEN"
    return {
        "schema_version": 1,
        "generated_at": iso(),
        "state": state,
        "probes": probes,
        "summary": {
            "green": sum(1 for probe in probes if probe["state"] == "GREEN"),
            "yellow": sum(1 for probe in probes if probe["state"] == "YELLOW"),
            "red": sum(1 for probe in probes if probe["state"] == "RED"),
        },
        "path": str(LATEST),
    }


def write_latest(payload: dict[str, Any]) -> None:
    LATEST.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{LATEST.name}.", dir=str(LATEST.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
    os.replace(tmp_name, LATEST)


def self_test() -> int:
    payload = aggregate()
    if payload.get("state") not in {"GREEN", "YELLOW", "RED"} or len(payload.get("probes") or []) < 3:
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    print("PASS bh-health-aggregate self-test")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd", choices=["status", "refresh", "self-test"])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "self-test":
        return self_test()
    payload = aggregate()
    if args.cmd == "refresh":
        write_latest(payload)
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True) if args.json else f"{payload['state']} {payload['summary']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
