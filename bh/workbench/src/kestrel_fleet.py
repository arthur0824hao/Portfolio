"""Kestrel fleet card backend logic (Woodpecker.Workbench.KestrelFleetSeatCard.20260805).

Arthur 2026-08-05 22:24 「之前說seat這邊要加一張特製的卡 是kestrel」: a 4-column read-only snapshot
of the kestrel opencode fleet slots (`.bh/config/agent-slots.yaml` -> `fleet_slots.kestrel`, a
sibling of `slots:` — NOT a roster seat). No operator action lives on this card anywhere; Arthur
does not want the fleet workers interruptible from a WB button (peripheral-vision workstyle).

Extracted out of server.py's route body (same pattern as agent_state.py — see server.py's own
comment on that import) purely so this pure per-slot computation can be unit-tested hermetically
with fixture data, independent of the live board reader / live fleet-slots JSON file / live
FastAPI app.
"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

# The current SSoT default for the kestrel fleet_slots block (Arthur 2026-08-04:「現在的餘光數量
# 只准有4個」). Used only as a fallback when agent-slots.yaml is missing/malformed — the card must
# never silently collapse to zero columns just because the config read failed.
DEFAULT_HOST = "node-x"
DEFAULT_COUNT = 4


#: Where the resident-loop hold lives. `wpt-fleet-orchestrator.sh loop` is fail-closed against this
#: file (exit 75), so while it exists NOTHING is dispatched, by design and by somebody's decision.
HOLD_REL = ".bh/sentinel-state/fleet/guide-resident-loop.hold"


def read_hold(work_root: Path | str | None, *, hold_path: Path | None = None) -> dict:
    """Is a hold in force, who set it, and since when.

    ★2026-08-19 (woodpecker), Arthur 「WB.home.fleet這邊的也修好」. This card had NO concept of the
    hold — measured: `grep -c hold kestrel_fleet.py` was 0 while the hold had been in force for
    **56 hours** (created 2026-08-16T08:24:11Z, status=HOLD, action=FLEET-MAXIMAL-SAFE-FRONTIER-
    20260815-V7). So the card rendered four empty slots, and on Arthur's screen

        「艦隊今天剛好沒有工作」   and   「有人按了停止鍵並寫下理由」

    were byte-identical. That is the same defect this whole card exists to prevent: the docstring
    above already promises "every configured slot is ALWAYS present so the frontend never has to
    guess why a column vanished" — and then let the single most load-bearing reason be invisible.

    ★ Read-only and deliberately so. Surfacing a hold is not the same as clearing one: the hold is
    shrike's safety decision, the file records which action it belongs to, and this function must
    never delete, rewrite or reinterpret it. `held: True` is information, never an invitation.

    Returns a dict that is ALWAYS shaped the same, so the frontend can render it unconditionally:
      {held: bool, path: str, fields: {...}, unreadable: str|None}
    `held=False` with `unreadable` set means "I could not tell" — which must not render as "clear".
    """
    p = Path(hold_path) if hold_path is not None else Path(work_root or ".") / HOLD_REL
    if not p.exists():
        return {"held": False, "path": str(p), "fields": {}, "unreadable": None}
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        # ★ A hold file that exists but cannot be read is NOT "no hold". Two opposite causes must
        #   not collapse into one render.
        return {"held": True, "path": str(p), "fields": {},
                "unreadable": f"{type(exc).__name__}: {exc}"}
    fields: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        if k and k not in fields:
            fields[k] = v.strip()
    return {"held": True, "path": str(p), "fields": fields, "unreadable": None}


def fleet_slots_config(agent_slots_doc: dict | None) -> tuple[str, int]:
    """(runtime_host, count) from the fleet_slots.kestrel block of agent-slots.yaml."""
    try:
        fleet = ((agent_slots_doc or {}).get("fleet_slots") or {}).get("kestrel") or {}
        host = str(fleet.get("runtime_host") or DEFAULT_HOST).strip() or DEFAULT_HOST
        count = int(fleet.get("count") or DEFAULT_COUNT)
        if count <= 0:
            count = DEFAULT_COUNT
        return host, count
    except Exception:
        return DEFAULT_HOST, DEFAULT_COUNT


def build_slot(slot_num: int, raw_slots: dict | None, row_lookup: Callable[[str], dict | None]) -> dict:
    """One column: {slot,row,counter,stage,leased_since,idle,degraded}.

    NO action/button field is ever produced here — that omission is load-bearing, not an
    oversight (see module docstring). `row_lookup` is injected so callers (the live route, or a
    hermetic PAT) can supply either the real `bh wpt-module-adapter list-rows` reader or a fixture
    board, without this function ever knowing the difference.

    Returns a dict for EVERY slot_num passed in, even when `raw_slots` has no entry for it
    (idle=True) or the row lookup fails (degraded=True) — never raises, never omits a key.
    """
    entry = (raw_slots or {}).get(str(slot_num)) or {}
    row_id = str(entry.get("row") or "").strip()
    leased_since = entry.get("t")
    if not row_id:
        return {"slot": slot_num, "row": None, "counter": None, "stage": None,
                "leased_since": None, "idle": True, "degraded": False}
    try:
        board_row = row_lookup(row_id)
    except Exception:
        board_row = None
    if board_row is None:
        return {"slot": slot_num, "row": row_id, "counter": None,
                "stage": "⚠ row 查不到（可能已 close/改名）", "leased_since": leased_since,
                "idle": False, "degraded": True}
    cur, tot = board_row.get("current"), board_row.get("total")
    # Counter display rule (Woodpecker.Workbench.KestrelFleetSeatCardPolish.20260805 stage 1):
    #   - total empty/None  → counter=None (欄位空白; both sides gone)
    #   - current empty/None but total present → "0/<tot>" (counter 從未跑過的列)
    #   - both present → "<cur>/<tot>"
    # The old `cur not in (None, "") and tot not in (None, "")` collapsed to null when ONLY
    # current was empty, leaving the card column blank for rows that were leased but never
    # ticked the counter — Arthur 2026-08-05 polish 「counter 顯示修正」.
    tot_present = tot not in (None, "")
    cur_present = cur not in (None, "")
    if not tot_present:
        counter = None
    elif cur_present:
        counter = f"{cur}/{tot}"
    else:
        counter = f"0/{tot}"
    stage_raw = str(board_row.get("stage") or "").strip()
    stage_summary = stage_raw.splitlines()[0][:160] if stage_raw else ""
    return {"slot": slot_num, "row": row_id, "counter": counter, "stage": stage_summary,
            "leased_since": leased_since, "idle": False, "degraded": False}


def build_snapshot(raw_slots: dict | None, count: int, row_lookup: Callable[[str], dict | None]) -> list[dict]:
    """`count` columns, slot 1..count, ALWAYS all present regardless of raw_slots content.

    This is the one hard contract in the row spec ("四欄永遠齊全（其中一個 slot 沒單時仍有該欄且標
    idle）") — a slot with no fleet-lease entry must still produce a column, not be skipped.
    """
    return [build_slot(n, raw_slots, row_lookup) for n in range(1, count + 1)]
