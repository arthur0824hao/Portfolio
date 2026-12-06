#!/usr/bin/env python3
"""ep-progress-freshness-lint — BH-side observability guard for the W-27 informed-zombie class.

Woodpecker W-27 / mem34518 (Lark 2026-07-09): a live experiment's epoch_progress.json can be written
either FLAT (`outputs/epoch_progress.json` — the D6V5 / FreqFusion-v5 / GATEATTR trainer) or NESTED
(`outputs/<run>/epoch_progress.json`). A NESTED-ONLY glob (`outputs/*/epoch_progress.json`) silently
misses the flat file → 0 DB progress rows → a DB-only liveness probe MISJUDGES a live run as a zombie
(the "informed-zombie" 病灶). Lark fixed the live probe (`ep/engine/worker.py:827` → rglob), but this
lint exists so the WHOLE class is machine-checked, not left to overnight human vigilance.

This is a READ-ONLY BH nerve (it never edits EP code — EP internals are Lark's domain; it reports).
Two parts:
  A) codebase lint — flag every nested-only `glob("*/epoch_progress.json")` call site in the EP tree as
     an informed-zombie regression risk (a flat-writer will be missed there). Cites mem34518.
  B) contract self-test — build temp fixtures (flat-fresh / nested-fresh / both-stale), run a reference
     file-OR-DB freshness probe over them, and assert the verdicts (fresh file with 0 DB rows → ALIVE,
     never zombie; both stale → zombie). Proves the invariant Lark's spec requires. Self-cleaning.

Usage: bh ep-progress-freshness-lint [--json] [--strict] [--ep-root <dir>]
  exit 0 = clean (or WARN-only), 1 = findings under --strict, or a contract self-test FAILURE (always).
"""
import sys
import os
import re
import json
import time
import tempfile
import shutil
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
EP_ROOT_DEFAULT = WORK / "Project" / "ExperimentPipeline" / "ep"
# Nested-only glob for the live-progress file: matches "*/epoch_progress.json" (or .jsonl) inside a
# glob(...) call. The safe forms are rglob("epoch_progress.json") or an explicit flat+nested cover.
NESTED_ONLY_RE = re.compile(r"""\.glob\(\s*['"][^'"]*\*/epoch_progress\.jsonl?['"]\s*\)""")
FRESH_WINDOW_S = 900  # a progress file/DB row newer than this ⇒ "fresh" (probe liveness horizon)


def scan_codebase(ep_root: Path) -> list:
    findings = []
    if not ep_root.exists():
        return [{"file": str(ep_root), "line": 0, "severity": "warn",
                 "reason": f"EP root not found ({ep_root}); cannot lint call sites", "code": ""}]
    for py in sorted(ep_root.rglob("*.py")):
        if "/tests/" in str(py) or py.name.startswith("test_"):
            continue  # test files legitimately construct/mock the buggy pattern
        try:
            lines = py.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for i, ln in enumerate(lines, 1):
            if NESTED_ONLY_RE.search(ln):
                findings.append({
                    "file": str(py.relative_to(WORK)) if str(py).startswith(str(WORK)) else str(py),
                    "line": i, "severity": "warn", "code": ln.strip(),
                    "reason": "nested-only epoch_progress glob misses a FLAT-writer "
                              "(outputs/epoch_progress.json) → 0 DB rows → informed-zombie false positive "
                              "(mem34518). Use rglob('epoch_progress.json') or explicitly cover flat+nested.",
                })
    return findings


# ---- Part B: reference file-OR-DB freshness probe + fixture self-test -------------------------------

def _file_progress_fresh(exp_dir: Path, now: float) -> bool:
    """Correct behavior: find epoch_progress.json in BOTH flat and nested layouts (rglob) and treat the
    run as file-fresh if ANY is newer than the liveness window. This is what a nested-only glob breaks."""
    outputs = exp_dir / "outputs"
    if not outputs.exists():
        return False
    for p in outputs.rglob("epoch_progress.json"):
        try:
            if now - p.stat().st_mtime <= FRESH_WINDOW_S:
                return True
        except OSError:
            continue
    return False


def _freshness_verdict(file_fresh: bool, db_fresh: bool) -> str:
    """The invariant Lark's spec mandates: file-OR-DB freshness. A run is ALIVE if EITHER source is fresh;
    only when BOTH are stale is it an informed-zombie. (DB-only was the bug — a fresh flat file with 0 DB
    rows must NOT read as zombie.)"""
    return "alive" if (file_fresh or db_fresh) else "zombie"


def contract_selftest() -> list:
    """Craft fixtures in a temp dir and assert the file-OR-DB freshness verdicts. Self-cleaning."""
    results = []
    tmp = Path(tempfile.mkdtemp(prefix="ep-freshness-lint-"))
    now = time.time()
    try:
        def _mk(name, rel, age_s):
            d = tmp / name / "outputs"
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text('{"epoch": 172, "total": 300}', encoding="utf-8")
            os.utime(p, (now - age_s, now - age_s))
            return tmp / name

        # Case 1: FLAT fresh file, 0 DB rows → must be ALIVE (the exact mem34518 incident).
        e1 = _mk("flat_fresh", "epoch_progress.json", 30)
        v1 = _freshness_verdict(_file_progress_fresh(e1, now), db_fresh=False)
        results.append({"case": "flat-fresh-file-zero-db", "expected": "alive", "got": v1,
                        "pass": v1 == "alive",
                        "detail": "flat outputs/epoch_progress.json fresh + 0 DB rows must NOT read zombie"})

        # Case 2: NESTED fresh file, 0 DB rows → ALIVE (the previously-covered layout).
        e2 = _mk("nested_fresh", "run0/epoch_progress.json", 30)
        v2 = _freshness_verdict(_file_progress_fresh(e2, now), db_fresh=False)
        results.append({"case": "nested-fresh-file-zero-db", "expected": "alive", "got": v2,
                        "pass": v2 == "alive", "detail": "nested layout still covered"})

        # Case 3: BOTH stale (old file, no DB) → zombie (true positive preserved).
        e3 = _mk("both_stale", "epoch_progress.json", FRESH_WINDOW_S + 600)
        v3 = _freshness_verdict(_file_progress_fresh(e3, now), db_fresh=False)
        results.append({"case": "file-stale-and-db-stale", "expected": "zombie", "got": v3,
                        "pass": v3 == "zombie", "detail": "genuinely dead run still flagged"})

        # Case 4: stale file but fresh DB → ALIVE (OR-semantics the other direction).
        e4 = _mk("db_only_fresh", "epoch_progress.json", FRESH_WINDOW_S + 600)
        v4 = _freshness_verdict(_file_progress_fresh(e4, now), db_fresh=True)
        results.append({"case": "file-stale-db-fresh", "expected": "alive", "got": v4,
                        "pass": v4 == "alive", "detail": "DB-fresh alone keeps run alive (OR semantics)"})

        # Case 5: regression witness — a NESTED-ONLY glob misses the flat file (proves why the lint matters).
        flat_missed_by_nested_glob = len(list((e1 / "outputs").glob("*/epoch_progress.json"))) == 0
        flat_found_by_rglob = len(list((e1 / "outputs").rglob("epoch_progress.json"))) == 1
        results.append({"case": "nested-glob-misses-flat", "expected": True,
                        "got": flat_missed_by_nested_glob and flat_found_by_rglob,
                        "pass": flat_missed_by_nested_glob and flat_found_by_rglob,
                        "detail": "nested-only glob returns 0 for a flat file; rglob finds it"})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return results


def main(argv) -> int:
    if "-h" in argv or "--help" in argv:
        print("ep-progress-freshness-lint — flag nested-only epoch_progress globs (informed-zombie "
              "risk, W-27/mem34518) + self-test the file-OR-DB freshness invariant. Read-only.")
        print("Usage: bh ep-progress-freshness-lint [--json] [--strict] [--ep-root <dir>]")
        return 0
    as_json = "--json" in argv
    strict = "--strict" in argv
    ep_root = EP_ROOT_DEFAULT
    if "--ep-root" in argv:
        i = argv.index("--ep-root")
        if i + 1 < len(argv):
            ep_root = Path(argv[i + 1])

    findings = scan_codebase(ep_root)
    selftest = contract_selftest()
    selftest_failed = [r for r in selftest if not r["pass"]]

    if as_json:
        print(json.dumps({"lint_findings": findings, "contract_selftest": selftest,
                          "selftest_failed": len(selftest_failed), "strict": strict},
                         ensure_ascii=False, indent=2))
    else:
        print("== codebase lint: nested-only epoch_progress globs (informed-zombie risk, mem34518) ==")
        if not findings:
            print("  clean — no nested-only epoch_progress glob call sites")
        for f in findings:
            print(f"  {'FAIL' if strict else 'WARN'} {f['file']}:{f['line']}  {f['code']}")
            print(f"       ↳ {f['reason']}")
        print("\n== contract self-test: file-OR-DB freshness invariant ==")
        for r in selftest:
            print(f"  {'PASS' if r['pass'] else 'FAIL'}  {r['case']}: expected={r['expected']} got={r['got']}"
                  f"  ({r['detail']})")
        print(f"\n{len(findings)} lint finding(s); {len(selftest_failed)} contract self-test FAILURE(s).")
        if findings:
            print("  → route fixes to Lark (EP owner); this nerve reports only, never edits EP code.")

    # exit 1 if a contract self-test genuinely broke (always), or lint findings under --strict.
    return 1 if (selftest_failed or (findings and strict)) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
