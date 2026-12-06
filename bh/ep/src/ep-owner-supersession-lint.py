#!/usr/bin/env python3
"""Fail closed on active text that revives EP/body owner as a permission gate."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


SURFACES = (
    "AGENTS.md",
    ".bh/docs/agents-md-modules",
    ".bh/docs/claude-md-modules",
    ".bh/personas",
    ".bh/prompts",
    ".bh/policies",
    ".bh/books",
    ".bh/config",
    ".bh/registry",
    ".claude/skills",
)
# Queryable canonical skills shape later cognition even when they are not part
# of the boot capsule.  Keep this list deliberately narrow: archival copies
# and unrelated skills are not active canon, but the two EP guidance skills
# must not silently revive the retired owner-as-permission model.
CANONICAL_SKILL_SURFACES = (
    "Project/BH-skills/skills/body-autonomy-preflight/SKILL.md",
    "Project/BH-skills/skills/ep-operator-companion/SKILL.md",
)
# Historical/audit trees keep superseded wording as evidence; they are not
# active cognition surfaces and must not block SessionStart.
EXCLUDED_PARTS = (".bh/personas/legacy", ".bh/registry/history", ".bh/registry/audit")
SUFFIXES = {".md", ".yaml", ".yml"}
FORBIDDEN = (
    # A bare phrase such as "EP owner authorization" in an active WPT is not the retired
    # Lark-exclusive mutation model.  Require an actual exclusivity/identity assertion; the more
    # specific patterns below still catch route/logic denial language independently.
    (
        "ep-owner",
        re.compile(
            r"\bEP[-\s]+(?:infra[-\s]+|body[-\s]+)?owner\b"
            r"(?=[^.。\n]{0,100}\b(?:Lark|only|sole|exclusive)\b)",
            re.IGNORECASE,
        ),
    ),
    ("lark-owns-ep", re.compile(r"\bLark\s+owns\s+(?:EP|execution)", re.IGNORECASE)),
    ("ep-equals-lark-owner", re.compile(r"\bEP\b.*=\s*Lark\s+owner", re.IGNORECASE)),
    ("ep-is-larks", re.compile(r"\bEP\s*(?:是|屬於|歸|=)\s*Lark", re.IGNORECASE)),
    ("ep-not-my-scope", re.compile(r"\bEP\b[^。\n]{0,40}不是[^。\n]{0,20}scope", re.IGNORECASE)),
    ("only-charter-route-review", re.compile(r"只能\s*charter[／/、\s]*route", re.IGNORECASE)),
    (
        "owner-route-restore",
        re.compile(r"(?:恢復|沒有合法)[^。\n]{0,10}owner\s*route|明示恢復[^。\n]{0,8}(?:EP\s*)?owner", re.IGNORECASE),
    ),
    ("body-owner-logic-denial", re.compile(r"越過\s*body\s*owner.*改\s*logic", re.IGNORECASE)),
    ("body-logic-owned", re.compile(r"body\s*logic.*(?:歸|belongs).*owner", re.IGNORECASE)),
    ("body-logic-edit-denial", re.compile(r"(?:不得|不准|不在).*改.*body\s*logic", re.IGNORECASE)),
    (
        "lark-ep-mutation-permission-gate",
        re.compile(
            r"\bEP\b.{0,80}(?:mutation|logic\s+repair).{0,80}(?:without|requires?).{0,40}\bLark\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ep-logic-route-lark",
        re.compile(r"\bEP\s+(?:logic|邏輯)\s*(?:→|->)\s*Lark\b", re.IGNORECASE),
    ),
    (
        "non-owner-body-logic-route-owner",
        re.compile(
            r"(?:非|non[-\s]?)owner.{0,80}(?:改|modify).{0,80}(?:body\s*)?logic"
            r".{0,80}(?:只能|僅能|must|only).{0,80}(?:route|交由).{0,80}owner",
            re.IGNORECASE,
        ),
    ),
)
TOMBSTONE = re.compile(
    r"(?:已廢|已棄用|廢棄|已刪|勿再用|不再|不是.{0,12}(?:專屬|權限)|不構成.{0,12}權限|"
    r"舊認知|舊規則|舊文字|舊模型|同病異形|前例|殘影|supersed\w*|supersession|"
    r"ep-owner-supersession-lint|"
    r"不得以.{0,24}(?:owner|body).{0,24}(?:拒絕|阻擋|延遲))",
    re.IGNORECASE,
)


def candidate_files(root: Path) -> list[Path]:
    files: set[Path] = set()
    for rel in SURFACES:
        target = root / rel
        if target.is_file():
            files.add(target)
        elif target.is_dir():
            files.update(p for p in target.rglob("*") if p.is_file() and p.suffix in SUFFIXES)
    for rel in CANONICAL_SKILL_SURFACES:
        target = root / rel
        if target.is_file():
            files.add(target)
    return sorted(
        p for p in files if not any(part in p.as_posix() for part in EXCLUDED_PARTS)
    )


def scan(root: Path) -> list[dict[str, object]]:
    violations: list[dict[str, object]] = []

    def inspect(path: Path, number: int, line: str) -> None:
        rules = [name for name, pattern in FORBIDDEN if pattern.search(line)]
        if rules and not TOMBSTONE.search(line):
            violations.append(
                {
                    "path": path.relative_to(root).as_posix(),
                    "line": number,
                    "rules": rules,
                    "text": line.strip(),
                }
            )

    for path in candidate_files(root):
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            inspect(path, number, line)

    # WPT stage/condition text is injected by boot-capsule, so it is an active
    # cognition surface too. Historical terminal rows remain audit evidence and
    # are deliberately excluded; only live nonterminal carriers can block boot.
    board = root / ".bh" / "sentinel-state" / "aster-active-plans.tsv"
    if board.is_file():
        sys.path.insert(0, str(root / ".bh/scripts/wpt"))
        from wpt_reader import read_wpt_rows
        live = {"active", "blocked", "pending", "in_progress", "in-progress"}
        for row in read_wpt_rows(board):
            status = (row.get("status") or "").strip().lower()
            if status in live:
                inspect(board, 0, "\t".join(str(row.get(k, "")) for k in row))
    return violations


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    root = Path(args.root).resolve()
    violations = scan(root)
    payload = {
        "ok": not violations,
        "root": str(root),
        "violation_count": len(violations),
        "violations": violations,
    }
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, sort_keys=True))
    elif violations:
        for item in violations:
            print(f"{item['path']}:{item['line']}: {','.join(item['rules'])}: {item['text']}")
    else:
        print("PASS: no active EP/body-owner permission text")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
