#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

try:
    import yaml
except Exception:
    yaml = None


WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3])).resolve()
TAXONOMY = WORK_ROOT / ".bh" / "policies" / "memory-tag-taxonomy.yaml"
DEFAULT_PREFIXES = ["data:", "root-cause:", "senior:", "config:", "pipeline:", "model:", "feature:"]


def load_policy() -> dict[str, Any]:
    if yaml is None or not TAXONOMY.exists():
        return {"canonical_prefixes": DEFAULT_PREFIXES, "message": "BH_MEMORY_TAG_WARNING"}
    return yaml.safe_load(TAXONOMY.read_text(encoding="utf-8")) or {}


def validate(tags_text: str, strict: bool = False) -> dict[str, Any]:
    policy = load_policy()
    prefixes = [str(p) for p in policy.get("canonical_prefixes") or DEFAULT_PREFIXES]
    tags = [tag.strip() for tag in tags_text.split(",") if tag.strip()]
    invalid = [tag for tag in tags if not any(tag.startswith(prefix) for prefix in prefixes)]
    return {
        "schema_version": 1,
        "state": "ok" if not invalid else ("blocked" if strict else "warning"),
        "strict": strict,
        "tags": tags,
        "invalid": invalid,
        "canonical_prefixes": prefixes,
        "message": policy.get("message", "BH_MEMORY_TAG_WARNING"),
        "policy": str(TAXONOMY),
    }


def self_test() -> int:
    ok = validate("data:bh,feature:memory", strict=True)
    bad = validate("random", strict=False)
    if ok["state"] != "ok" or bad["state"] != "warning":
        print(json.dumps({"ok": ok, "bad": bad}, ensure_ascii=False))
        return 1
    print("PASS bh-memory-tag-validate self-test")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tags", default="")
    parser.add_argument("--strict", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        return self_test()
    payload = validate(args.tags, args.strict)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    elif payload["state"] != "ok":
        print(f"{payload['message']} invalid={','.join(payload['invalid'])} allowed={','.join(payload['canonical_prefixes'])}")
    return 1 if payload["state"] == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())
