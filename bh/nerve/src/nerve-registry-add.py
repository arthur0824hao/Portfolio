#!/usr/bin/env python3
"""nerve-registry-add — flock-safe, auto-quoting append to .bh/registry/nerve-registry.yaml.

Why this exists (Finch 2026-06-21, checkup tick 840): nerve-registry was registered only by hand-editing
the 460+-entry YAML. A description containing `: ` (colon-space) or other YAML metachars silently broke the
whole registry parse → fail-closed immune (nerve.registry-coverage + registries-yaml both FAIL). This mirrors
`cron-registry add` (which already has a flock-safe registrar) but adds:
  - the new entry is built via yaml.safe_dump → correct quoting BY CONSTRUCTION (no manual quoting traps),
  - post-append the WHOLE file is re-parsed; if it broke, the append is ROLLED BACK (never leave it broken),
  - duplicate-name refusal, flock against concurrent edits.

Usage:
  nerve-registry-add.py --name X.py --path .bh/scripts/X.py --tier 3 --owner CURRENT_SEAT \
      --category sensor --description '...' [--capabilities reads-fs,writes-fs] [--status active]
Exit: 0 ok / 2 usage / 3 duplicate / 4 parse-validate-fail(rolled back) / 5 registry-missing
"""
from __future__ import annotations
import argparse, datetime, fcntl, os, sys
from pathlib import Path
import yaml

WR = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
REG = WR / ".bh/registry/nerve-registry.yaml"
sys.path.insert(0, str(Path(__file__).parent / "nerve"))
from current_seats import current_seat_names


def _load(text):
    """整份解析。v5 檔案約 7 MB，有 C loader 就用（快很多）。"""
    loader = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
    return yaml.load(text, Loader=loader) or {}


def _v5_entry(e):
    """schema v5 的 entry 外形（Study-Heron 2026-11-24）：舊欄位收進 source_metadata.nerve-registry，
    觀測與計算欄位一律 UNKNOWN／空，等 registry 重建流程實際觀測後填；這支工具不假造觀測結果。"""
    legacy = dict(e)
    return {
        "name": e["name"], "owner": e["owner"], "path": e["path"], "status": e["status"],
        "description": e["description"], "last_audited": e["last_audited"],
        "source_identity": "path:" + e["path"], "source_origins": ["nerve-registry"],
        "aliases": [], "cli_entries": [], "source_metadata": {"nerve-registry": [legacy]},
        "node_kind": "unclassified", "primitive_class": None, "observed_calls": [], "observed_call_sites": [],
        "source_observation": {"parser": None, "state": "UNKNOWN", "issues": ["added-by-nerve-registry-add-not-yet-observed"]},
        "computed_layer": "UNKNOWN", "computed_depth": None,
    }


def _insert_into_entries(original, block):
    """把新的一筆插在 entries 清單的最後一筆之後。v5 的 entries 後面還有 source_inventory、
    computed_projection 等頂層鍵，往檔尾加會讓整份解析失敗（舊做法）。只做文字插入，不重寫整份
    （檔內有 anchor／alias，重寫會改掉別人的內容）。"""
    import re
    m = re.search(r"(?m)^entries:[ \t]*$", original)
    if not m:
        raise RuntimeError("registry has no top-level 'entries:' line")
    nxt = re.search(r"(?m)^[A-Za-z_][A-Za-z0-9_-]*:", original[m.end():])
    if not block.endswith("\n"):
        block += "\n"
    if not nxt:
        return original.rstrip("\n") + "\n" + block
    cut = m.end() + nxt.start()
    head = original[:cut]
    if not head.endswith("\n"):
        head += "\n"
    return head + block + original[cut:]


def _current_owner_names() -> set[str]:
    return current_seat_names(WR)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", required=True)
    ap.add_argument("--path", required=True)
    ap.add_argument("--tier", type=int, default=3)
    ap.add_argument("--owner", required=True, help="current owner ID from selected Harness CURRENT-SEATS.json")
    ap.add_argument("--category", default="tool")
    ap.add_argument("--description", required=True)
    ap.add_argument("--capabilities", default="reads-fs")
    ap.add_argument("--status", default="active")
    ap.add_argument("--last-audited", default=None, help="YYYY-MM-DD (default: today)")
    args = ap.parse_args()

    try:
        current_owners = _current_owner_names()
    except Exception as exc:
        print(f"✗ cannot verify current owner: {exc}", file=sys.stderr)
        return 2
    if args.owner.strip().casefold() not in current_owners:
        print(f"✗ owner is not a current Harness seat: {args.owner!r}", file=sys.stderr)
        return 2
    args.owner = args.owner.strip().casefold()

    if not REG.exists():
        print(f"✗ registry missing: {REG}", file=sys.stderr)
        return 5

    entry = {
        "name": args.name,
        "tier": args.tier,
        "owner": args.owner,
        "category": args.category,
        "path": args.path,
        "status": args.status,
        "description": args.description,                       # safe_dump quotes this correctly
        "capabilities": [c.strip() for c in args.capabilities.split(",") if c.strip()],
        "last_audited": args.last_audited or datetime.date.today().isoformat(),
    }

    with REG.open("r+", encoding="utf-8") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            original = fh.read()
            doc = _load(original)
            existing = {e.get("name") for e in doc.get("entries", []) if isinstance(e, dict)}
            if args.name in existing:
                print(f"✗ duplicate nerve name already registered: {args.name}", file=sys.stderr)
                return 3
            if args.path in {e.get("path") for e in doc.get("entries", []) if isinstance(e, dict)}:
                print(f"✗ path already registered: {args.path}", file=sys.stderr)
                return 3
            # build the appended block via safe_dump (correct quoting by construction)
            block = yaml.safe_dump([_v5_entry(entry)], allow_unicode=True, sort_keys=False, default_flow_style=False)
            new_text = _insert_into_entries(original, block)
            # validate the WHOLE file parses + entry count grew by exactly 1, else rollback
            check = _load(new_text)
            if (not isinstance(check, dict) or len(check.get("entries", [])) != len(doc.get("entries", [])) + 1
                    or check["entries"][:-1] != doc.get("entries", [])            # 既有各筆一字不變
                    or check["entries"][-1].get("path") != args.path               # 新的一筆在最後、內容對
                    or {k: v for k, v in check.items() if k != "entries"} != {k: v for k, v in doc.items() if k != "entries"}):  # 其他頂層鍵不變
                print("✗ post-append validation failed — rolled back (not written)", file=sys.stderr)
                return 4
            fh.seek(0); fh.write(new_text); fh.truncate()
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)

    print(f"nerve-registry: added {args.name} (tier={args.tier} owner={args.owner} category={args.category})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
