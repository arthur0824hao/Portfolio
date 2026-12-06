"""Read existing driver and completed-tick receipts; never tick or deliver a wake."""
from __future__ import annotations

import json
from datetime import datetime
import math
import socket
import time
from pathlib import Path
from typing import Any


def read_driver_health(work_root: Path, *, now: float | None = None) -> dict[str, Any]:
    observed = time.time() if now is None else now
    result: dict[str, Any] = {
        "schema": "bh/wag-driver-health/v1",
        "state": "RED",
        "ok": False,
        "observed_at_epoch": observed,
        "last_tick_epoch": None,
        "driver_heartbeat_epoch": None,
        "driver_age_seconds": None,
        "age_seconds": None,
        "scope": "driver-and-tick-health-only; not delivery or consumption",
    }
    try:
        root = work_root.resolve()
        path = root / ".bh/sentinel-state/wag-standalone-tick-loop.json"
        if path.is_symlink():
            raise ValueError("DRIVER_STATE_SYMLINK")
        driver = json.loads(path.read_text(encoding="utf-8"))
        epoch, interval, pid = driver.get("epoch"), driver.get("interval"), driver.get("pid")
        if (type(epoch) not in (int, float) or not math.isfinite(epoch)
                or type(interval) is not int or not 1 <= interval <= 60
                or type(pid) is not int or pid <= 0):
            raise ValueError("INVALID_DRIVER_HEARTBEAT")
        result.update(driver_heartbeat_epoch=epoch, driver_age_seconds=round(observed - epoch, 3),
                      interval_seconds=interval, stale_after_seconds=3 * interval, pid=pid,
                      host=driver.get("host"))
        if driver.get("schema") != "bh/wag-thread-driver/v1":
            raise ValueError("DRIVER_SCHEMA_MISMATCH")
        if driver.get("host") != socket.gethostname().split(".")[0]:
            raise ValueError("DRIVER_HOST_MISMATCH")
        tick_path = root / ".bh/sentinel-state/workbench-autonomic-governor.json"
        if tick_path.is_symlink():
            raise ValueError("TICK_STATE_SYMLINK")
        tick = json.loads(tick_path.read_text(encoding="utf-8"))
        if (tick.get("schema") != "bh/wag-thread-countdown/v1"
                or tick.get("host") != driver["host"]
                or tick.get("ok") is not True):
            raise ValueError("INVALID_TICK_RECEIPT")
        stamp = tick.get("generated_at")
        if not isinstance(stamp, str):
            raise ValueError("INVALID_TICK_TIME")
        completed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if completed.tzinfo is None:
            raise ValueError("TICK_TIME_WITHOUT_TIMEZONE")
        tick_epoch = completed.timestamp()
        result.update(last_tick_epoch=tick_epoch, age_seconds=round(observed - tick_epoch, 3))
        if tick_epoch > observed + 1:
            raise ValueError("TICK_CLOCK_IN_FUTURE")
        if driver.get("status") != "running":
            raise ValueError("DRIVER_NOT_RUNNING")
        if epoch > observed + 1:
            raise ValueError("DRIVER_CLOCK_IN_FUTURE")
        if observed - epoch > 3 * interval:
            raise ValueError("DRIVER_HEARTBEAT_STALE")
        if observed - tick_epoch > 3 * interval:
            raise ValueError("WAG_TICK_STALE")
        cmdline = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
        expected = str(root / ".bh/scripts/wag-standalone-tick-loop.sh").encode()
        if expected not in cmdline:
            raise ValueError("DRIVER_PROCESS_IDENTITY_MISMATCH")
        result.update(state="GREEN", ok=True, reason="DRIVER_AND_TICK_FRESH")
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        result["reason"] = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    return result
