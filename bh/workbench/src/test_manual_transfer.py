"""Backend PAT for manual-transfer response normalization."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from manual_transfer import (normalize_manual_transfer_result, split_inbox_messages,
                             message_sha, resolve_picks, canonical_quick_reply)
from manual_transfer import build_option_reply, parse_inbox_option_block


# ── Selective-transfer inbox identity + pick resolution ─────────────────────────────────────────────────────
# Regression PAT for Arthur's 2026-07-16 bug (reported 3×): ticking inbox messages transferred 0 / said
# "nothing selected". Root cause = split contract — frontend keyed on message_sha256 + sent inbox_messages,
# while /api/transfer/candidates emitted only ordinal `idx` and /api/transfer/execute read only inbox_idx, so
# the per-message id was undefined and every ticked row collapsed to one key. These tests drive the SHARED
# helpers both endpoints now use, so a re-drift fails here instead of in Arthur's browser.
_INBOX = (
    "## [2026-07-16T02:00:00+08:00] from raven type=blocker priority=urgent\n\nFirst message body A.\n\n"
    "## [2026-07-16T02:01:00+08:00] from shrike type=milestone priority=normal\n\nSecond message body B.\n\n"
    "## [2026-07-16T02:02:00+08:00] from aster type=directive priority=urgent\n\nThird message body C.\n\n"
)


def test_split_inbox_yields_one_entry_per_header() -> None:
    msgs = split_inbox_messages(_INBOX)
    assert len(msgs) == 3
    assert "raven" in msgs[0][0] and "body A" in msgs[0][1]
    assert "aster" in msgs[2][0] and "body C" in msgs[2][1]


def test_message_sha_is_stable_and_unique_per_message() -> None:
    msgs = split_inbox_messages(_INBOX)
    shas = [message_sha(h, b) for h, b in msgs]
    assert len(set(shas)) == 3                       # every message distinct
    assert message_sha(*msgs[0]) == shas[0]          # deterministic


def test_resolve_by_sha_picks_exactly_the_ticked_message() -> None:
    # THE bug: tick the 2nd message → exactly index 1 moves, nothing else.
    msgs = split_inbox_messages(_INBOX)
    target_sha = message_sha(*msgs[1])
    picked, skipped = resolve_picks(msgs, {target_sha}, [])
    assert picked == {1}
    assert skipped == 0


def test_resolve_by_sha_multiple() -> None:
    msgs = split_inbox_messages(_INBOX)
    want = {message_sha(*msgs[0]), message_sha(*msgs[2])}
    picked, skipped = resolve_picks(msgs, want, [])
    assert picked == {0, 2}
    assert skipped == 0


def test_resolve_stale_sha_is_skipped_never_mismoved() -> None:
    # A sha for a message no longer present (TOCTOU) must NOT resolve to some other row.
    msgs = split_inbox_messages(_INBOX)
    picked, skipped = resolve_picks(msgs, {"deadbeef" * 8}, [])
    assert picked == set()
    assert skipped == 1


def test_resolve_ordinal_backcompat_still_works() -> None:
    msgs = split_inbox_messages(_INBOX)
    picked, skipped = resolve_picks(msgs, set(), [0, 2])
    assert picked == {0, 2}
    assert skipped == 0


def test_candidates_id_equals_execute_resolution() -> None:
    # Integration: the id the candidates endpoint hands the UI (message_sha) is the SAME key execute resolves.
    # This is the exact leg that was broken — the UI's m.id must round-trip to the right message on execute.
    msgs = split_inbox_messages(_INBOX)
    candidate_ids = [message_sha(h, b) for h, b in msgs]   # what /api/transfer/candidates emits as m.id
    for want_index, cid in enumerate(candidate_ids):
        picked, skipped = resolve_picks(msgs, {cid}, [])   # what /api/transfer/execute does with it
        assert picked == {want_index}, f"candidate id for msg {want_index} resolved to {picked}"
        assert skipped == 0


def test_removal_keeps_unpicked_and_source_shrinks() -> None:
    # Mirror the execute move-delete: picked rows leave, the rest stay (proves it MOVES, not copies).
    msgs = split_inbox_messages(_INBOX)
    picked, _ = resolve_picks(msgs, {message_sha(*msgs[1])}, [])
    keep = [h + b for i, (h, b) in enumerate(msgs) if i not in picked]
    moved = [msgs[i][0] + msgs[i][1] for i in sorted(picked)]
    assert len(keep) == 2 and len(moved) == 1
    assert "body B" in moved[0]
    assert all("body B" not in k for k in keep)      # the moved message is GONE from the source


def test_applied_pretty_json_is_successful() -> None:
    result = normalize_manual_transfer_result(0, '{\n  "mode": "applied",\n  "reassigned": []\n}\n')
    assert result["ok"] is True
    assert result["mode"] == "applied"


def test_prefixed_nested_applied_envelope_uses_outer_valid_mode() -> None:
    result = normalize_manual_transfer_result(
        0,
        'warning: transfer started\n'
        '{"mode":"applied","actor":"arthur",'
        '"reassigned":[{"id":"x","ok":true}],'
        '"transfer":{"id":"x","ok":true}}\n',
    )
    assert result["ok"] is True
    assert result["mode"] == "applied"
    assert result["transfer"]["actor"] == "arthur"


def test_blocked_without_ok_is_fail_closed_and_preserves_evidence() -> None:
    result = normalize_manual_transfer_result(
        1,
        '{"mode":"blocked","antigen":"transfer-missing-explicit-actor",'
        '"blocked_reason":"missing explicit BH_AGENT"}',
    )
    assert result["ok"] is False
    assert result["antigen"] == "transfer-missing-explicit-actor"
    assert result["blocked_reason"] == "missing explicit BH_AGENT"


def test_invalid_response_is_fail_closed() -> None:
    result = normalize_manual_transfer_result(0, "warning only")
    assert result["ok"] is False
    assert result["antigen"] == "transfer-invalid-response"


def test_quick_reply_presets_are_canonical_and_fail_closed() -> None:
    assert canonical_quick_reply("ACK") == "收到，我會處理。"
    assert canonical_quick_reply("need-info") == "請補充目前的驗收條件或 blocker。"
    assert canonical_quick_reply("arbitrary-message") is None


def test_option_block_parser_and_exact_reply_body() -> None:
    options = parse_inbox_option_block("plain\n- [ ] A. 先採用\n- [ ] B. 先驗證\n- [ ] 其他：")
    assert options == [
        {"choice": "A", "label": "先採用", "choice_label": "A. 先採用"},
        {"choice": "B", "label": "先驗證", "choice_label": "B. 先驗證"},
        {"choice": "其他", "label": "其他", "choice_label": "其他. 其他"},
    ]
    assert build_option_reply("2026-07-29T05:00:00Z", "A. 先採用", "已看過") == (
        "↳ 勾選回覆[2026-07-29T05:00:00Z]: A. 先採用（已看過）"
    )


def test_option_reply_fails_closed_on_arbitrary_choice() -> None:
    try:
        build_option_reply("2026-07-29T05:00:00Z", "arbitrary", "")
    except ValueError:
        pass
    else:
        raise AssertionError("arbitrary choice must fail closed")
