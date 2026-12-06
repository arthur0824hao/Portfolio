#!/usr/bin/env python3
"""wag-prompt-budget — byte-budget gate for .bh/prompts/wag (Woodpecker-18 Q2=A, Arthur A).

Same「一進一出，只降不升」discipline CLAUDE.md uses (doctrine/maintenance-protocol): the total bytes of
the WAG prompt corpus may only RATCHET DOWN, never grow. Prevents the「single policy N inline copies →
drift」bloat W-15/W-17/W-18 diagnosed. Pointer-ify canon summaries (→ CLAUDE.md/doctrine) instead of
re-embedding them; keep only load-bearing 1-liners inline.

  wag-prompt-budget.py                # check: current vs budget; ratchet DOWN if smaller; report
  wag-prompt-budget.py --json
  wag-prompt-budget.py --set          # (re)baseline the budget to current total (use after a reduction)

Budget file: .bh/prompts/wag/.byte-budget (single integer = the ceiling).
Exit 0 always (advisory/antigen, never blocks a pulse); over-budget prints a WARN for the immune sweep.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

WORK_ROOT = Path(__file__).resolve().parents[2]
WAG_DIR = WORK_ROOT / ".bh" / "prompts" / "wag"
BUDGET_FILE = WAG_DIR / ".byte-budget"


def _corpus_bytes() -> int:
    total = 0
    for p in sorted(WAG_DIR.rglob("*.md")):
        try:
            total += p.stat().st_size
        except OSError:
            pass
    return total


def main() -> int:
    args = sys.argv[1:]
    as_json = "--json" in args
    do_set = "--set" in args
    current = _corpus_bytes()
    try:
        budget = int(BUDGET_FILE.read_text().strip()) if BUDGET_FILE.exists() else current
    except (ValueError, OSError):
        budget = current

    if do_set or not BUDGET_FILE.exists():
        BUDGET_FILE.write_text(f"{current}\n")
        budget = current
        action = "baselined"
    elif current < budget:
        # 只降不升: a genuine reduction ratchets the ceiling DOWN so it can never grow back.
        BUDGET_FILE.write_text(f"{current}\n")
        action = "ratcheted-down"
        budget = current
    elif current > budget:
        action = "OVER-BUDGET"
    else:
        action = "at-budget"

    over = current > budget
    out = {"ok": not over, "current": current, "budget": budget, "over_by": max(0, current - budget), "action": action}
    if as_json:
        print(json.dumps(out))
    else:
        if over:
            print(f"⚠ wag-prompt-budget OVER by {current - budget}B (current={current} > budget={budget}). "
                  f"Pointer-ify canon → CLAUDE.md/doctrine, keep only load-bearing 1-liners; do NOT re-embed policy copies.")
        else:
            print(f"wag-prompt-budget OK: current={current}B budget={budget}B ({action}).")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:  # noqa: BLE001
        sys.exit(0)  # advisory, never block
