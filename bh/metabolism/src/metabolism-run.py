#!/usr/bin/env python3
"""metabolism-run — the Q5 book-traversal metabolism orchestrator (P-Aster-378 Q5=A).

The three-layer metabolism engine's TOP layer: instead of a hardcoded item list, this traverses every
body's 代謝書 (<body>.metabolism.yaml, the 4th nerve book) and, per metabolite, runs its detector,
compares to threshold, and digests — `auto` items run their auto_action, `plant-wpt` items plant a WPT
row + inbox spec for the owner (ban_needs_steward_terminal: no silent drop). Produces a per-body delta
report (ok / over / digested / planted).

SAFETY: DRY-RUN by default — detectors always run (read-only, idempotent by the metabolism-book
contract), but NO auto_action executes and NO WPT is planted unless --apply is passed. This lets an
operator see what a metabolism round WOULD do before letting it mutate.

Detectors are trusted-internal shell (authored by each body's owner, like the immune suites); each runs
under a timeout. A detector that errors/times out is reported as `detector-error`, never silently OK.
"""
from __future__ import annotations
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
_TEMPLATE = "metabolism-book.template.yaml"
_DETECTOR_TIMEOUT = int(os.environ.get("METABOLISM_DETECTOR_TIMEOUT", "45"))

try:
    import yaml
except ImportError:
    print("ERROR: PyYAML required", file=sys.stderr)
    sys.exit(1)


def discover_books(root: Path) -> list[Path]:
    return sorted(p for p in root.rglob("*.metabolism.yaml") if p.name != _TEMPLATE)


def _run_detector(cmd: str) -> tuple[int | None, str]:
    """Run a detector shell command → (int result, error-msg). Returns (None, msg) on error/timeout."""
    try:
        out = subprocess.run(["bash", "-c", cmd], capture_output=True, text=True,
                             timeout=_DETECTOR_TIMEOUT, cwd=str(WORK_ROOT))
    except subprocess.TimeoutExpired:
        return None, f"timeout>{_DETECTOR_TIMEOUT}s"
    except Exception as e:  # noqa: BLE001
        return None, f"exec-error:{e}"
    raw = (out.stdout or "").strip().splitlines()
    last = raw[-1].strip() if raw else ""
    try:
        return int(last), ""
    except ValueError:
        return None, f"non-int-output:{last[:40]!r} rc={out.returncode}"


def _over_threshold(count: int, threshold) -> bool:
    try:
        return count > int(threshold)
    except (TypeError, ValueError):
        return False


def evaluate_book(book: Path, apply: bool) -> dict:
    data = yaml.safe_load(book.read_text(encoding="utf-8")) or {}
    body = data.get("body", book.name.replace(".metabolism.yaml", ""))
    owner = data.get("owner", "?")
    mets = list(data.get("metabolites") or []) + list(data.get("body_specific") or [])
    results = []
    for m in mets:
        mid = m.get("id", "?")
        det = m.get("detector", "")
        digestion = m.get("digestion", "plant-wpt")
        threshold = m.get("threshold", 0)
        severity = m.get("severity", "P?")
        if not det or det.strip().startswith("<"):
            results.append({"id": mid, "status": "detector-missing", "digestion": digestion,
                            "severity": severity, "detail": "no runnable detector (placeholder)"})
            continue
        count, err = _run_detector(det)
        if count is None:
            results.append({"id": mid, "status": "detector-error", "digestion": digestion,
                            "severity": severity, "detail": err})
            continue
        over = _over_threshold(count, threshold)
        entry = {"id": mid, "status": "over" if over else "ok", "count": count,
                 "threshold": threshold, "digestion": digestion, "severity": severity}
        if over:
            # DIGEST (or, in dry-run, describe what would happen).
            if digestion == "auto":
                action = m.get("auto_action", "")
                entry["action"] = action
                entry["digested"] = _do_auto(action) if apply else "dry-run"
            else:  # plant-wpt
                entry["planted"] = _do_plant(body, owner, mid, count, threshold) if apply else "dry-run"
        results.append(entry)
    over = [r for r in results if r["status"] == "over"]
    return {
        "body": body, "owner": owner, "book": str(book.relative_to(WORK_ROOT)),
        "total": len(results),
        "ok": sum(1 for r in results if r["status"] == "ok"),
        "over": len(over),
        "errors": sum(1 for r in results if r["status"] in ("detector-error", "detector-missing")),
        "results": results,
    }


def _do_auto(action: str) -> str:
    if not action:
        return "no-auto_action"
    out = subprocess.run(["bash", "-c", action], capture_output=True, text=True,
                         timeout=_DETECTOR_TIMEOUT * 2, cwd=str(WORK_ROOT))
    return f"ran rc={out.returncode}"


def _do_plant(body: str, owner: str, mid: str, count: int, threshold) -> str:
    wpt_id = f"Metabolism.{body}.{mid}.auto"
    label = f"代謝: {body}/{mid} 超閾 (count={count} > {threshold}) — digest per {body}.metabolism.yaml"
    r = subprocess.run(["bash", "-c",
        f"bh wpt-module-adapter.sh upsert-leaf --id {wpt_id} --parent '' "
        f"--label {json.dumps(label, ensure_ascii=False)} --stage 'metabolism auto-plant' "
        f"--status active --owner {owner} --writer finch"],
        capture_output=True, text=True, timeout=30, cwd=str(WORK_ROOT))
    return f"planted {wpt_id} rc={r.returncode}"


def main() -> int:
    ap = argparse.ArgumentParser(description="metabolism book-traversal orchestrator (Aster-378 Q5)")
    ap.add_argument("--apply", action="store_true", help="actually digest (run auto_action / plant WPTs); default DRY-RUN")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--body", help="restrict to one body")
    args = ap.parse_args()

    books = discover_books(WORK_ROOT)
    if args.body:
        books = [b for b in books if b.name.replace(".metabolism.yaml", "") == args.body]
    reports = [evaluate_book(b, args.apply) for b in books]
    summary = {
        "mode": "apply" if args.apply else "dry-run",
        "books": len(reports),
        "total_metabolites": sum(r["total"] for r in reports),
        "over": sum(r["over"] for r in reports),
        "errors": sum(r["errors"] for r in reports),
        "bodies": reports,
    }

    if args.json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        print(f"metabolism-run [{summary['mode']}]: {summary['books']} 代謝書, "
              f"{summary['total_metabolites']} metabolites, {summary['over']} over-threshold, "
              f"{summary['errors']} detector-error/missing")
        for r in reports:
            print(f"\n  ▸ {r['body']} (owner={r['owner']}): ok={r['ok']} over={r['over']} err={r['errors']}")
            for m in r["results"]:
                if m["status"] == "over":
                    tail = m.get("digested") or m.get("planted") or ""
                    print(f"    ⚠ {m['id']} [{m['severity']}] count={m.get('count')}>{m.get('threshold')} "
                          f"→ {m['digestion']} {tail}")
                elif m["status"] in ("detector-error", "detector-missing"):
                    print(f"    ✗ {m['id']} {m['status']}: {m.get('detail','')}")
        if not args.apply and summary["over"]:
            print(f"\n  (dry-run: {summary['over']} 項超閾未消解；--apply 實際 digest)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
