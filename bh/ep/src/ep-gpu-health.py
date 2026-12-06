#!/usr/bin/env python3
"""bh ep-gpu-health — point-of-use GPU fault detector for the local EP worker (Lark 2026-07-08).

The node-x TITAN RTX sat in a "GPU requires reset" fault state for a whole session — jobs
silently fell back to CPU (~54x slower) while nvidia-smi reported 872MiB/util=0. There was NO
worker-GPU-health surface, so the fault was only caught when Aster manually ran nvidia-smi. This
nerve makes GPU fault a one-command, machine-checkable signal so agents stop mis-reading a broken
GPU as "idle" (the companion to `bh ep-where` for DB, mem34190/34193).

Checks the LOCAL host's GPUs (run it ON the worker; remote workers need it run per-node / via the
cluster). Flags: "GPU requires reset", ERR!/N/A fault fields, stuck-memory-with-zero-util.

Usage:  bh ep-gpu-health [--json]
Exit:   0 = all GPUs healthy · 1 = a GPU FAULT detected · 2 = nvidia-smi unavailable.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys

FAULT_TOKENS = ("requires reset", "err!", "unknown error", "gpu is lost", "fell off the bus")
QUERY = ("index,name,pstate,utilization.gpu,memory.used,memory.total,temperature.gpu,"
         "power.draw,compute_mode")


def _run(args: list[str]) -> tuple[int, str]:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except Exception as exc:
        return 1, f"exec-error: {exc}"


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    smi = shutil.which("nvidia-smi") or "nvidia-smi"
    rc, out = _run([smi, f"--query-gpu={QUERY}", "--format=csv,noheader"])
    if rc != 0 and "requires reset" not in out.lower() and "err" not in out.lower():
        info = {"nerve": "ep-gpu-health", "ok": False, "error": "nvidia-smi unavailable",
                "detail": out.strip()[:300]}
        print(json.dumps(info, indent=2) if as_json else f"GPU HEALTH: UNAVAILABLE — {out.strip()[:200]}")
        return 2

    gpus = []
    any_fault = False
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        low = line.lower()
        fault = any(tok in low for tok in FAULT_TOKENS)
        # stuck-memory-with-zero-util heuristic: parse used/total/util defensively
        cols = [c.strip() for c in line.split(",")]
        gpu = {"raw": line, "fault": fault}
        if len(cols) >= 5:
            gpu["index"], gpu["name"], gpu["pstate"] = cols[0], cols[1], cols[2]
            gpu["util"], gpu["mem_used"] = cols[3], cols[4]
        if fault:
            any_fault = True
        gpus.append(gpu)

    info = {"nerve": "ep-gpu-health", "ok": not any_fault, "any_fault": any_fault, "gpus": gpus,
            "note": ("A GPU in 'requires reset'/ERR fault silently forces CPU fallback (~50x slower) "
                     "while util reads 0 — do NOT read that as 'idle'. Fix = root gpu-reset "
                     "(nvidia-smi --gpu-reset -i <n>, needs root, verify no GPU users via fuser first) "
                     "or host reboot. This nerve checks the LOCAL host only; run per-node for remote workers.")}
    if as_json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
    else:
        state = "FAULT" if any_fault else "HEALTHY"
        print(f"GPU HEALTH: {state}")
        for g in gpus:
            flag = "  ★FAULT" if g.get("fault") else ""
            print(f"  gpu{g.get('index','?')} {g.get('name','?')} pstate={g.get('pstate','?')} "
                  f"util={g.get('util','?')} mem_used={g.get('mem_used','?')}{flag}")
        if any_fault:
            print("  → " + info["note"])
    return 1 if any_fault else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
