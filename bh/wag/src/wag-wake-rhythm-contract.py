#!/usr/bin/env python3
"""Validate the BH/WAG wake rhythm split."""

from __future__ import annotations

import argparse
import json
import os
import tempfile
from pathlib import Path
from typing import Any


WORK_ROOT = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))).resolve()
POLICY_PATH = WORK_ROOT / ".bh" / "policies" / "wake-rhythm-contract.md"
PROMPT_PATH = WORK_ROOT / ".bh" / "prompts" / "wag" / "agent-cruise.md"


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def validate(policy_path: Path = POLICY_PATH, prompt_path: Path = PROMPT_PATH) -> dict[str, Any]:
    policy = read_text(policy_path)
    prompt = read_text(prompt_path)
    issues: list[dict[str, str]] = []

    for term in ("Fixed main loop", "WAG action pulse", "proprioception"):
        if term not in policy:
            issues.append({"code": "policy_missing_term", "term": term, "path": str(policy_path)})
    for term in ("WAG action pulse", "固定主循環", "proprioception", "全 0/none"):
        if term not in prompt:
            issues.append({"code": "prompt_missing_term", "term": term, "path": str(prompt_path)})
    if "你有 actionable inbox 或 WPT leaf" in prompt:
        issues.append({"code": "prompt_uses_old_absolute_work_claim", "path": str(prompt_path)})
    for placeholder in ("{pulse_reason}", "{processing_icd_count}", "{blocked_wpt_count}", "{gpd_unread_count}"):
        if placeholder not in prompt:
            issues.append({"code": "prompt_missing_placeholder", "term": placeholder, "path": str(prompt_path)})

    return {
        "schema_version": 1,
        "state": "ok" if not issues else "blocked",
        "policy_path": str(policy_path),
        "prompt_path": str(prompt_path),
        "issues": issues,
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        policy = root / "policy.md"
        prompt = root / "agent-cruise.md"
        policy.write_text(
            "Fixed main loop\nWAG action pulse\nproprioception\n",
            encoding="utf-8",
        )
        prompt.write_text(
            "本次是 WAG action pulse，不是固定主循環代謝。"
            "proprioception 全 0/none {pulse_reason} {processing_icd_count} "
            "{blocked_wpt_count} {gpd_unread_count}\n",
            encoding="utf-8",
        )
        ok = validate(policy, prompt)
        if ok["state"] != "ok":
            print("FAIL expected ok " + json.dumps(ok, ensure_ascii=False), flush=True)
            return 1
        prompt.write_text("你有 actionable inbox 或 WPT leaf。\n", encoding="utf-8")
        bad = validate(policy, prompt)
        if bad["state"] != "blocked" or not any(issue["code"] == "prompt_uses_old_absolute_work_claim" for issue in bad["issues"]):
            print("FAIL expected old prompt issue " + json.dumps(bad, ensure_ascii=False), flush=True)
            return 1
    print("PASS wag-wake-rhythm-contract self-test")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--policy-path", default=str(POLICY_PATH))
    parser.add_argument("--prompt-path", default=str(PROMPT_PATH))
    args = parser.parse_args()

    if args.self_test:
        return self_test()
    payload = validate(Path(args.policy_path), Path(args.prompt_path))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"WAG_WAKE_RHYTHM state={payload['state']} issues={len(payload['issues'])}")
        for issue in payload["issues"][:8]:
            print(json.dumps(issue, ensure_ascii=False, sort_keys=True))
    return 0 if payload["state"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
