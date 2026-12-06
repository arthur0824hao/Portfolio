"""Pure response normalization for the authenticated Workbench manual-transfer route."""

from __future__ import annotations

import hashlib
import json
import re as _re
from json import JSONDecoder
from typing import Any


# Inbox quick-reply contract (Raven.WB.InboxQuickReplyButtons.20260729).
# The browser sends only one of these stable preset ids; the API rehydrates the
# canonical message so a mutable DOM cannot silently change the operator reply.
QUICK_REPLY_MESSAGES: dict[str, str] = {
    "ack": "收到，我會處理。",
    "progress": "已收到，正在處理，完成後回報證據。",
    "need-info": "請補充目前的驗收條件或 blocker。",
    "done": "已完成，請查看回傳證據。",
}


def canonical_quick_reply(preset: str) -> str | None:
    """Return the canonical message for a quick-reply preset, or ``None``."""
    return QUICK_REPLY_MESSAGES.get(str(preset or "").strip().lower())


_OPTION_LINE = _re.compile(r"^\s*-\s*\[\s*\]\s*([A-Z])\.\s*(.*?)\s*$")
_OTHER_OPTION_LINE = _re.compile(r"^\s*-\s*\[\s*\]\s*(其他)\s*[:：]?\s*(.*?)\s*$")


def parse_inbox_option_block(body: str) -> list[dict[str, str]]:
    """Extract the canonical unchecked option block without changing plain messages."""
    options: list[dict[str, str]] = []
    for line in str(body or "").splitlines():
        match = _OPTION_LINE.match(line) or _OTHER_OPTION_LINE.match(line)
        if not match:
            continue
        choice = match.group(1)
        label = match.group(2).strip() or choice
        options.append({"choice": choice, "label": label, "choice_label": f"{choice}. {label}"})
    return options


def build_option_reply(source_msg_ts: str, choice_label: str, free_text: str = "") -> str:
    """Build the only message shape accepted by the option quick-reply route."""
    timestamp = str(source_msg_ts or "").strip()
    if not timestamp or "\n" in timestamp or "]" in timestamp or len(timestamp) > 160:
        raise ValueError("invalid source message timestamp")
    selected = str(choice_label or "").strip()
    match = _re.match(r"^([A-Z])\.\s*(.+?)$", selected)
    if not match:
        match = _re.match(r"^(其他)\s*[:：]?\s*(.*?)$", selected)
    if not match:
        raise ValueError("invalid option choice label")
    choice = match.group(1)
    label = match.group(2).strip() or choice
    extra = str(free_text or "").strip()
    if len(extra) > 2000:
        raise ValueError("free text too long")
    return f"↳ 勾選回覆[{timestamp}]: {choice}. {label}（{extra}）"

# ── Selective-transfer inbox identity (shared by /api/transfer/candidates + /api/transfer/execute) ──────────
# The 2026-07-16 bug (Arthur reported 3×: 「勾了卻只轉 1 則 / nothing selected」) was a split contract — the
# frontend keyed on a per-message stable id (message_sha256) + sent inbox_messages, while the two backend legs
# still spoke ordinal `idx`. These helpers are the ONE definition of message identity + pick resolution, so both
# endpoints agree and a PAT can verify the exact code path (not a re-implementation).
_MSG_SPLIT = _re.compile(r"(?m)^(## \[[^\]]+\][^\n]*)$")


def split_inbox_messages(raw: str) -> list[tuple[str, str]]:
    """Split an inbox.md blob into [(header, body), ...] on the `## [ts] from … type=… priority=…` headers."""
    parts = _MSG_SPLIT.split(raw or "")
    return [(parts[i], parts[i + 1] if i + 1 < len(parts) else "")
            for i in range(1, len(parts), 2)]


def message_sha(header: str, body: str) -> str:
    """Stable identity of one inbox message = sha256(header+body). Survives ordinal renumbering."""
    return hashlib.sha256((header + body).encode("utf-8")).hexdigest()


def resolve_picks(msgs: list[tuple[str, str]], want_sha, inbox_idx) -> tuple[set[int], int]:
    """Resolve which message indices to move. Returns (picked_indices, skipped_stale).

    want_sha: iterable of message_sha256 the caller ticked (the stable path the frontend sends).
    inbox_idx: iterable of ordinals (back-compat only).
    A wanted sha that no longer matches ANY current message is counted in skipped_stale and never moved —
    TOCTOU-safe: a message that arrived/left/changed since the candidates load cannot be mis-moved by a stale
    ordinal. (This is the whole reason identity is a content hash and not a row number.)
    """
    picked: set[int] = set()
    skipped = 0
    have: dict[str, int] = {}
    for i, (h, b) in enumerate(msgs):
        have.setdefault(message_sha(h, b), i)  # first occurrence wins on exact-duplicate messages
    for sha in (want_sha or ()):
        idx = have.get(str(sha))
        if idx is None:
            skipped += 1
        else:
            picked.add(idx)
    for i in (inbox_idx or ()):
        if 0 <= int(i) < len(msgs):
            picked.add(int(i))
    return picked, skipped


def _parse_json_payload(stdout: str) -> dict[str, Any] | None:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass

    # Keep compatibility with wrappers that prepend logs or pretty-print JSON.
    decoder = JSONDecoder()
    found: dict[str, Any] | None = None
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            found = found or value
            # raw_decode at the outer brace consumes the complete envelope.
            # Stop here so a nested transfer object cannot masquerade as the
            # command result.
            mode = str(value.get("mode") or "").strip().lower()
            if mode in {"applied", "blocked"}:
                return value
    return found


def normalize_manual_transfer_result(returncode: int, stdout: str) -> dict[str, Any]:
    """Return a fail-closed API payload while retaining transfer blocker evidence."""

    parsed = _parse_json_payload(stdout)
    if parsed is None:
        return {
            "ok": False,
            "mode": "blocked",
            "antigen": "transfer-invalid-response",
            "blocked_reason": "manual transfer returned no valid JSON response",
            "transfer": {"raw": (stdout or "")[-1000:], "rc": returncode},
        }

    mode = str(parsed.get("mode") or "").strip().lower()
    valid_mode = mode in {"applied", "blocked"}
    blocked = returncode != 0 or mode == "blocked" or parsed.get("ok") is False or not valid_mode
    if not blocked:
        return {"ok": True, "mode": mode, "transfer": parsed}

    return {
        "ok": False,
        "mode": "blocked" if mode not in {"applied", "blocked"} else mode,
        "antigen": parsed.get("antigen") or "transfer-blocked",
        "blocked_reason": parsed.get("blocked_reason") or "manual transfer was blocked",
        "transfer": parsed,
    }


# ── Recipient ownership contract (Finch.Workbench.TransferRecipientOwnershipPromptRepair, Raven mem41525) ────
# A row that arrived by transfer carries its origin in the stage prefix:
#     "[BH transfer <from>→<to> by=<who> trigger=<why> receipt=<ref> <ts>]"
# The selective-transfer UI used to surface ONLY <from> ("← source seat"), so the covering seat could not tell
# WHO moved the work, WHY, WHEN, or where the receipt is — it read like managed-for, not owned. This parses the
# WHOLE contract so the recipient prompt can state it. Shared by /api/transfer/candidates and its PAT (one
# source of truth for the parse, so the surface and the test cannot drift).
_TRANSFER_STAGE_RE = _re.compile(r"^\[BH transfer ([A-Za-z0-9_.-]+)\s*→\s*([A-Za-z0-9_.-]+)")
_TRANSFER_BY_RE = _re.compile(r"\bby=(\S+)")
_TRANSFER_TRIGGER_RE = _re.compile(r"\btrigger=(\S+)")
_TRANSFER_RECEIPT_RE = _re.compile(r"\breceipt=(\S+)")
_TRANSFER_TS_RE = _re.compile(r"(\d{4}-\d\d-\d\dT[\d:]+Z)")


def parse_transfer_stage(stage: str) -> dict[str, str]:
    """Return the recipient ownership contract for a HELD row's stage prefix, or {} if it is not a transfer.

    Keys (all str, "" when a field is absent from an older-format prefix):
        transferred_from / transferred_to / transferred_by / transfer_trigger / transfer_receipt / transfer_ts
    """
    stage = stage or ""
    m = _TRANSFER_STAGE_RE.match(stage)
    if not m:
        return {}

    def _f(rx):
        mm = rx.search(stage)
        return mm.group(1) if mm else ""

    return {
        "transferred_from": m.group(1).lower(),
        "transferred_to": m.group(2).lower(),
        "transferred_by": _f(_TRANSFER_BY_RE),
        "transfer_trigger": _f(_TRANSFER_TRIGGER_RE),
        "transfer_receipt": _f(_TRANSFER_RECEIPT_RE),
        "transfer_ts": _f(_TRANSFER_TS_RE),
    }
