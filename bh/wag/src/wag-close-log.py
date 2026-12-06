#!/usr/bin/env python3
"""wag-close-log — canonical writer for the WAG heartbeat close receipt (Aster route mem34125:
no registered writer existed, so agents hand-appended raw JSON to the log — schema drift + a bare-nerve gap).

Appends ONE schema-consistent JSON line to .bh/sentinel-log/aster-wag-heartbeat-close.jsonl (the WAG
heartbeat/cruise-clear close receipt every seat writes when it closes a tick). ts is stamped automatically;
memory_ids/evidence accept JSON or plain strings; every field is present (missing → "") so downstream readers
+ heartbeat-close-lint don't trip on ragged rows. Fail-open on write (never break the caller's close).

  bh wag-close-log --agent <seat> --close-shape <shape> --status <s> --evidence <e> \
                   [--fingerprint F] [--source S] [--agent-commands C] [--self-directed-seed D] \
                   [--tool-defect-route R] [--next N] [--memory-ids '[1,2]'] [--json] [--lint]
"""
from __future__ import annotations
import argparse, json, os, time
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
LOG = WORK / ".bh/sentinel-log/aster-wag-heartbeat-close.jsonl"
FIELDS = ["ts", "agent", "fingerprint", "source", "close_shape", "status", "agent_commands",
          "self_directed_seed", "tool_defect_route", "paper_or_nonpaper_next", "memory_ids", "evidence"]


def _coerce(v):
    """Pass through a JSON value if the string parses as one (list/dict), else keep the raw string."""
    if v is None:
        return ""
    try:
        return json.loads(v)
    except Exception:
        return v


def _coerce_ids(v):
    """memory_ids is ALWAYS a list (Aster mem34127: `--memory-ids 34126` wrote a scalar, breaking the
    list-typed column). Accepts a JSON array, a bare scalar (→ wrapped), or a comma-separated string."""
    if not v:
        return []
    try:
        j = json.loads(v)
        return j if isinstance(j, list) else [j]          # scalar int/str → wrap in a list
    except Exception:
        return [int(x) if x.strip().lstrip("-").isdigit() else x.strip()
                for x in str(v).split(",") if x.strip()]  # plain "34126" / "34126,34127"


def main() -> int:
    ap = argparse.ArgumentParser(prog="bh wag-close-log")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--close-shape", default="")
    ap.add_argument("--status", default="")
    ap.add_argument("--evidence", default="")
    ap.add_argument("--fingerprint", default="")
    ap.add_argument("--source", default="workbench-autonomic-governor")
    ap.add_argument("--agent-commands", default="")
    ap.add_argument("--self-directed-seed", default="")
    ap.add_argument("--tool-defect-route", default="")
    ap.add_argument("--next", dest="paper_or_nonpaper_next", default="")
    ap.add_argument("--memory-ids", default="[]")
    ap.add_argument("--lint", action="store_true", help="run heartbeat-close-lint on evidence (warn-only)")
    ap.add_argument("--dry-run", action="store_true", help="build+print the record but do NOT append (for tests/preview — avoids polluting the live close-log)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    rec = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "agent": a.agent, "fingerprint": a.fingerprint, "source": a.source,
        "close_shape": a.close_shape, "status": a.status, "agent_commands": a.agent_commands,
        "self_directed_seed": a.self_directed_seed, "tool_defect_route": a.tool_defect_route,
        "paper_or_nonpaper_next": a.paper_or_nonpaper_next,
        "memory_ids": _coerce_ids(a.memory_ids), "evidence": _coerce(a.evidence),
    }
    rec = {k: rec.get(k, "") for k in FIELDS}   # canonical field order + no missing keys

    lint_note = ""
    if a.lint:
        try:
            import subprocess
            r = subprocess.run(["python3", str(WORK / ".bh/scripts/sensors/heartbeat-close-lint.py"),
                                "--json", "--evidence", str(rec["evidence"])],
                               capture_output=True, text=True, timeout=15)
            lint_note = (r.stdout or "").strip()[:200]
        except Exception:
            lint_note = ""

    # Finch.BH.WagCloseLogLintWriteSideEffectRepair.20260720 (Aster, memory:46037): --lint's own
    # docstring calls it a check ("run heartbeat-close-lint on evidence"), and it is a DIFFERENT flag
    # from --dry-run -- but before this fix only --dry-run skipped the append below, so a caller using
    # --lint alone (to check, not to actually close) still permanently wrote a real record to the
    # canonical close-log. Aster hit this literally: ok=true printed, and a blank-fields row landed in
    # aster-wag-heartbeat-close.jsonl, polluting heartbeat provenance/gate reads. --lint now skips the
    # write exactly like --dry-run -- a flag named after a checking tool must not have permanent
    # side effects regardless of what other close-detail flags accompany it.
    if a.dry_run or a.lint:
        _mode = "dry-run" if a.dry_run else "lint"
        print(json.dumps({"ok": True, "dry_run": a.dry_run, "lint_only": a.lint and not a.dry_run,
                          "would_write": rec, "lint": lint_note}, ensure_ascii=False)
              if a.json else f"wag-close-log [{_mode}]: would append {a.agent} {rec['close_shape']} (not written)"
              + (f"  [lint: {lint_note}]" if lint_note else ""))
        return 0

    ok = True
    try:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except OSError as e:
        ok = False
        print(json.dumps({"ok": False, "error": str(e)[:160]}, ensure_ascii=False))
        return 0

    if a.json:
        print(json.dumps({"ok": ok, "wrote": rec, "log": str(LOG), "lint": lint_note}, ensure_ascii=False))
    else:
        print(f"wag-close-log: appended {a.agent} {rec['close_shape']} → {LOG}" + (f"  [lint: {lint_note}]" if lint_note else ""))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"ok": False, "error": str(e)[:160]}, ensure_ascii=False))
        raise SystemExit(0)
