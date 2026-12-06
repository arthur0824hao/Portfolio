#!/usr/bin/env python3
"""Send a glossary proposal to Finch without authoring incomplete canonical terms.

A proposal is not an accepted definition. The terminology v2 registry requires
Arthur/Finch-owned fields that a caller cannot infer from a term and a sentence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

import yaml


GRANT_OPTIONS = (
    "approval-file", "signature-file", "parent-approval-file",
    "parent-signature-file", "kind-approval-file", "kind-signature-file",
)


class Refused(Exception):
    pass


def run_bh(*args: str) -> dict:
    try:
        proc = subprocess.run(["bh", *args], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Refused(f"MOTOR_UNAVAILABLE:{type(exc).__name__}") from exc
    result = None
    outputs = (proc.stdout, proc.stderr) if proc.returncode == 0 else (proc.stderr, proc.stdout)
    for output in outputs:
        try:
            parsed = json.loads(output)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            result = parsed
            break
    if result is None:
        raise Refused("MOTOR_INVALID_RESPONSE")
    if proc.returncode != 0:
        raise Refused(str(result.get("reason") or result.get("code") or result.get("error") or "MOTOR_REFUSED"))
    return result


def inspect_term(data: object, term: str) -> None:
    if not isinstance(data, dict) or data.get("schema_version") != 2 or not isinstance(data.get("terms"), list):
        raise Refused("TERMINOLOGY_V2_UNAVAILABLE")
    metadata = data.get("metadata")
    required = metadata.get("required_term_fields") if isinstance(metadata, dict) else None
    if not isinstance(required, list) or "concept_id" not in required or "authority" not in required:
        raise Refused("TERMINOLOGY_CONTRACT_UNAVAILABLE")
    wanted = term.casefold()
    for entry in data["terms"]:
        if not isinstance(entry, dict):
            raise Refused("TERMINOLOGY_INVALID_TERM")
        aliases = entry.get("aliases") or []
        if not isinstance(aliases, list):
            raise Refused("TERMINOLOGY_INVALID_TERM")
        names = [entry.get("key"), entry.get("term"), *aliases]
        if any(isinstance(name, str) and name.casefold() == wanted for name in names):
            raise Refused("TERM_ALREADY_IN_REGISTRY")


def propose(args: argparse.Namespace) -> dict:
    if not args.term.strip() or not args.definition.strip() or any(c in args.term for c in "\r\n\0"):
        raise Refused("PROPOSAL_EMPTY_OR_INVALID_TERM")
    row = run_bh("wpt-module-adapter", "get-row", "--id", args.wpt_id, "--json")
    actual = row.get("row") if row.get("ok") else None
    if (not isinstance(actual, dict) or actual.get("id") != args.wpt_id or
            actual.get("status") != "active" or
            args.sender.casefold() not in {str(actual.get("owner", "")).casefold(),
                                           str(actual.get("agent", "")).casefold()}):
        raise Refused("WPT_NOT_ACTIVE_OR_SENDER_UNBOUND")
    try:
        yaml_bytes = args.yaml.read_bytes()
        inspect_term(yaml.safe_load(yaml_bytes), args.term)
    except (OSError, yaml.YAMLError, UnicodeError) as exc:
        raise Refused(f"TERMINOLOGY_SOURCE_UNAVAILABLE:{type(exc).__name__}") from exc
    source_sha256 = hashlib.sha256(yaml_bytes).hexdigest()
    body = (
        "詞彙提案（不是 canonical 定義；尚未寫入 terminology.yaml）\n"
        f"WPT：{args.wpt_id}\n提案席位：{args.sender}\n詞：{args.term}\n"
        f"建議定義：{args.definition}\n"
        "請 Finch 讀取原生 Thread 後檢查 terminology.yaml v2 required_term_fields，"
        "獨立消化並以完整欄位寫 pending；Arthur 決定後才可啟用。\n"
        f"提案時來源 SHA-256：{source_sha256}\n"
    )
    with tempfile.TemporaryDirectory(prefix="bh-glossary-proposal-") as scratch:
        body_file = Path(scratch) / "BODY.zh-TW.md"
        body_file.write_text(body, encoding="utf-8")
        command = ["thread-notice", "--kind", "Agent", "--recipient", "Finch",
                   "--sender", args.sender, "--request-id", args.wpt_id,
                   "--topic", "glossary-proposal", "--notice-kind", "HANDOFF",
                   "--body-file", str(body_file)]
        if args.thread_root:
            command.extend(("--thread-root", str(args.thread_root)))
        for option in GRANT_OPTIONS:
            value = getattr(args, option.replace("-", "_"))
            if value:
                command.extend(("--" + option, str(value)))
        receipt = run_bh(*command)
    if (receipt.get("state") not in {"DELIVERED", "ALREADY_PRESENT"} or
            receipt.get("kind") != "Agent" or receipt.get("recipient") != "Finch" or
            not receipt.get("message_id") or not receipt.get("sha256")):
        raise Refused("THREAD_READBACK_UNVERIFIED")
    return {"state": ("PROPOSAL_STAGED_TEMP_NOT_CANONICAL" if args.thread_root else
                      "PROPOSAL_DELIVERED_NOT_CANONICAL"), "wpt_id": args.wpt_id,
            "terminology_sha256": source_sha256, "thread": receipt}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("term")
    parser.add_argument("definition", help="suggestion, not a canonical definition")
    parser.add_argument("--wpt-id", required=True,
                        help="ID of an active WPT whose owner or agent is the sending seat")
    parser.add_argument("--sender", required=True, help="seat recorded in that WPT; not proof of prime identity")
    parser.add_argument("--yaml", type=Path, required=True, help=argparse.SUPPRESS)
    parser.add_argument("--thread-root", type=Path, help="approved TEMP fixture; not formal Finch delivery")
    for option in GRANT_OPTIONS:
        parser.add_argument("--" + option, type=Path)
    args = parser.parse_args(argv)
    try:
        output = propose(args)
    except Refused as exc:
        print(json.dumps({"state": "BLOCKED", "reason": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 4
    print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
