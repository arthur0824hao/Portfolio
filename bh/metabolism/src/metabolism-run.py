#!/usr/bin/env python3
"""metabolism-run — the Q5 book-traversal metabolism orchestrator (P-Aster-378 Q5=A).

Only live books participate. --inventory lists declarations without executing commands.
Default dry-run executes enabled detectors (trusted shell, not a sandbox). CLI --apply
retains WPT upserts and the reviewed forage aggregation. Destructive auto actions
additionally require --apply-destructive. Never apply as a census.
"""
from __future__ import annotations
import argparse
import shlex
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


def discover_files(root: Path, suffixes: str | tuple[str, ...]):
    """Discover live books in BH source roots; exclude historical copies and mounted trees."""
    blocked = set("""
        tmp receipts worktree clone rerun-history migrations .git .hg .svn secrets .ssh
        .codex-attachments .venv node_modules __pycache__ _to_delete to_delete worktrees
        archive archives history backup backups evidence temp .cache artifacts vendor
        .pytest_cache venv site-packages .ruff_cache .tox fixtures .local .venv-linux .conda
    """.split())
    sources = {".bh", "note", "Project", "runtime", "plugins", "Study"}
    cold = {".bh/Weaver/force-update", ".bh/Thread", ".bh/Metabolism", ".bh/sentinel-state",
            ".bh/state", ".bh/Loom&Weave", ".bh/runtime", "note/ICD", "Study/BH/Continuity"}
    mountinfo = Path("/proc/self/mountinfo")
    mounts = {Path(x.split()[4].replace("\\040", " ")) for x in mountinfo.read_text().splitlines()} if mountinfo.exists() else set()
    if root.is_symlink() or root.absolute() in mounts:
        raise ValueError(f"unverified book root: {root}")
    stack = [root]
    while stack:
        base = stack.pop()
        project = base.parent == root / "Project" and base.name != ".bh"
        with os.scandir(base) as entries:
            for entry in entries:
                name = entry.name
                if entry.is_symlink() or name.lower() in blocked or "partial-rsync" in name:
                    continue
                path = Path(entry.path)
                if entry.is_dir(follow_symlinks=False):
                    if base == root and name not in sources:
                        continue
                    # External projects own their implementation; only read their root books and BH subtree.
                    if project and name != ".bh":
                        continue
                    if path.absolute() not in mounts and path.relative_to(root).as_posix() not in cold:
                        stack.append(path)
                elif name.endswith(suffixes) and entry.is_file(follow_symlinks=False) and path.absolute() not in mounts:
                    yield path


def discover_books(root: Path) -> list[Path]:
    found = {}
    # Identical name/content copies collapse. Conflicting sources cannot be applied silently.
    for p in sorted(discover_files(root, ".metabolism.yaml"),
                    key=lambda p: (p.parent==root/'.bh/books',len(p.parts),str(p))):
        if p.name == _TEMPLATE:continue
        if p.name in found:
            if p.read_bytes()!=found[p.name].read_bytes():
                raise ValueError(f"conflicting books: {found[p.name]} and {p}")
            continue
        found[p.name]=p
    return sorted(found.values())


def _run_detector(cmd: str) -> tuple[int | None, str]:
    """Run a detector shell command → (int result, error-msg). Returns (None, msg) on error/timeout."""
    try:
        out = subprocess.run(["bash", "-o", "pipefail", "-c", cmd], capture_output=True, text=True,
                             timeout=_DETECTOR_TIMEOUT, cwd=str(WORK_ROOT))
    except subprocess.TimeoutExpired:
        return None, f"timeout>{_DETECTOR_TIMEOUT}s"
    except Exception as e:  # noqa: BLE001
        return None, f"exec-error:{e}"
    if out.returncode != 0:
        return None, f"detector-failed rc={out.returncode}"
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


def evaluate_book(book: Path, apply: bool, allow_destructive=False, inventory=False, *, publish_wpt=False) -> dict:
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
        if m.get("enabled") is False:
            results.append({"id":mid, "status":"disabled", "detail":m.get("reason","")})
            continue
        if not isinstance(threshold,int) or isinstance(threshold,bool) or digestion not in ("auto","plant-wpt"):
            results.append({"id":mid,"status":"detector-error","detail":"invalid threshold or digestion"})
            continue
        if not isinstance(det,str) or not det.strip() or det.strip().startswith("<"):
            results.append({"id": mid, "status": "detector-missing", "digestion": digestion,
                            "severity": severity, "detail": "no runnable detector (placeholder)"})
            continue
        if inventory:
            results.append({"id":mid,"status":"declared","digestion":digestion,"threshold":threshold})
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
                if apply and publish_wpt and body=="forage" and mid=="funnel-backlog-untriaged" and shlex.split(action, comments=True)==["bh","forage-funnel-metabolite","--apply"]:
                    entry["digested"] = _do_auto("bh forage-funnel-metabolite --apply")
                elif apply and not allow_destructive:
                    entry.update(digested="blocked: requires --apply --apply-destructive", blocked_by="destructive-auto-gate")
                else:
                    entry["digested"] = _do_auto(action) if apply else "dry-run"
            else:  # plant-wpt
                entry["plant_candidate"] = {
                    "candidate_id":f"{body}.{mid}", "idempotency_key":f"metabolism/{body}/{mid}",
                    "owner":owner, "action":"plant-wpt","eligible":False,
                    "required_delivery":["wpt-row","owner-inbox","durable-receipt"]}
                if apply and publish_wpt:
                    entry["planted"] = _do_plant(body, owner, mid, count, threshold)
                else:
                    entry["planted"] = "hand-off-required: review bounded mutation set" if apply else "dry-run"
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


def _do_plant(body, owner, mid, count, threshold):
    # The original CLI upserts a stable WPT ID. Never interpolate book fields into shell.
    wpt_id = f"Metabolism.{body}.{mid}.auto"
    label = f"代謝: {body}/{mid} 超閾 (count={count} > {threshold}) — digest per {body}.metabolism.yaml"
    command = ["bh","wpt-module-adapter.sh","upsert-leaf","--id",wpt_id,"--parent","",
               "--label",label,"--stage","metabolism auto-plant","--status","active",
               "--owner",str(owner),"--writer","finch"]
    result = subprocess.run(command,capture_output=True,text=True,timeout=30,cwd=str(WORK_ROOT))
    return f"wpt-upsert {wpt_id} rc={result.returncode}; inbox/receipt unverified"


def main() -> int:
    ap = argparse.ArgumentParser(description="metabolism book-traversal orchestrator (Aster-378 Q5)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="upsert WPTs and run reviewed non-destructive aggregations")
    mode.add_argument("--inventory", action="store_true", help="read declarations only; never execute detector shell")
    ap.add_argument("--apply-destructive",action="store_true",help="requires --apply and reviewed actions")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--body", help="restrict to one body")
    args = ap.parse_args()

    if args.apply_destructive and not args.apply:ap.error("--apply-destructive requires --apply")
    books = discover_books(WORK_ROOT)
    if args.body:
        books = [b for b in books if b.name.replace(".metabolism.yaml", "") == args.body]
    reports = [evaluate_book(b, args.apply, args.apply_destructive, args.inventory, publish_wpt=args.apply) for b in books]
    summary = {
        "mode": "inventory" if args.inventory else "apply" if args.apply else "dry-run",
        "disabled": sum(m["status"]=="disabled" for r in reports for m in r["results"]),
        "declared": sum(m["status"]=="declared" for r in reports for m in r["results"]),
        "books": len(reports),
        "total_metabolites": sum(r["total"] for r in reports),
        "over": sum(r["over"] for r in reports),
        "errors": sum(r["errors"] for r in reports),
        "bodies": reports,
    }

    if args.inventory and not args.json:
        print(f"inventory: {len(books)} books, {summary['declared']} enabled, {summary['disabled']} disabled, {summary['errors']} malformed. No detectors executed.")
        return 0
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
