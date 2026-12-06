#!/usr/bin/env python3
"""wag-workset-block-classify.py — classify whether an agent's directed WPT workset is
FULLY BLOCKED on unwakeable blockers (Finch-224, Arthur all-A 2026-05-31 + Aster caveat).

Background (P-Finch-224): WAG send_wpt_prompt (.bh/Workbench/wag.sh) emits "推進 WPT…禁止 idle"
for ANY active WPT, with no fully-blocked guard. When ALL directed WPT are blocked on UNWAKEABLE
blockers (Arthur has no pane / usage-condition has no agent owner), the owner is catch-22'd: can't
advance (blocked) yet forbidden to idle → forced to manufacture low-ROI work. Arthur directive
mem17117「WAG 要去叫醒該歸屬讓他解掉 block / pulse block_owner not owner」未覆蓋這個 edge case.

This classifier (called by wag.sh BEFORE send_wpt_prompt) determines, per directed WPT, whether the
owner has any ACTIONABLE path, and classifies each blocker. Aster caveat (P-Finch-224 review):
- Q1: detector must NOT be limited to explicit blocker-child rows — condition-gate / usage-accumulation
  rows (e.g. BH.A2A.Phase2DogfoodGate at 0/3 ledger) are unwakeable too. Include them.
- Q2: classification must be explicit in output (arthur-unwakeable / condition-gate / routed-to-agent)
  so WAG can log WHY it skipped the owner prompt.
- Q3: caller uses a distinct prompt + log label for fully-blocked mode.

CONSERVATIVE bias: when uncertain, classify as `actionable` (→ owner still gets pulsed). Better to
over-pulse than to wrongly silence a workset the owner could actually advance.

block classes per WPT:
  actionable          : owner has an active child owned by self, OR the row itself is advanceable
                        (no blocker, not a condition-gate) → owner SHOULD be pulsed.
  arthur-unwakeable   : has an active child owned by arthur (e.g. *.ArthurDecision.Arthur).
  routed-to-agent     : has an active child owned by another live pane (wren/aster/lark) → that
                        agent is the wakeable block_owner; owner shouldn't be pulsed (WAG should
                        pulse the agent per Arthur mem17117).
  condition-gate      : current<total + a usage/condition marker in stage, no actionable child
                        (e.g. dogfood ledger 0/3) → unblocks on a metric change, not a wakeable agent.

fully_blocked = (workset non-empty) AND (every WPT class ∈ {arthur-unwakeable, routed-to-agent,
                condition-gate}) AND (no WPT is `actionable`).

Usage:
  wag-workset-block-classify.py <agent> <workset-csv>   → JSON {fully_blocked, classes, per_wpt[]}
  wag-workset-block-classify.py --self-test
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work")))
TSV = Path(os.environ.get("WAG_WPT_TSV", str(WORK / ".bh/sentinel-state/aster-active-plans.tsv")))
# Roster SSoT (P-Finch-343 Q1=A; this file's corvus cascade-miss was recurrence #3): names come
# from agent-slots.yaml via lib/bh_agents — never hardcode the roster here again.
sys.path.insert(0, str(WORK / ".bh" / "scripts" / "lib"))
from bh_agents import agent_regex, agent_set  # noqa: E402

LIVE_PANES = agent_set()
_AGENT_RE = agent_regex()
# status values meaning the row is no longer an active blocker
DONE_LIKE = re.compile(r"^(done|superseded|obsolete|consumed|archived|rejected)", re.I)
# stage/label markers identifying a usage/condition-gated row (unwakeable; unblocks on a metric)
CONDITION_MARKER = re.compile(
    r"condition-gate|usage-accumulation|usage-gated|dogfood|ledger \d|/3\b|/\d runs|blocked-on-usage",
    re.I,
)
# Aster 2026-06-03 route-repair (Lark WAG friction): WPTs that are status=active but mark their block
# in the STAGE text (not status=blocked, not an explicit blocker-child row) were mis-classified
# `actionable` → owner catch-22-pulsed. Detect the two common stage-text block idioms Lark uses:
#   arthur/icd-blocked  → unwakeable (Arthur has no pane; ICD answer == Arthur)
#   premature/gated/await-land → condition-gate (unblocks when other WPTs land / a condition changes)
STAGE_ARTHUR_BLOCKED = re.compile(
    # English idioms + Chinese (BH is bilingual; stages are often written 中文「待 Arthur / 等 Arthur /
    # Arthur 拍板/裁定/答」). Without the 中文 alternatives these mis-classified as actionable → mis-pulse
    # (Finch-277/280 WPTs blocked on Arthur kept being pulsed). Arthur 2026-06-04 repeated-pulse fix.
    r"await[\s_-]*arthur|awaiting[\s_-]*arthur|arthur[\s_-]*answer"
    r"|blocked[\s_-]*on[\s_-]*(?:icd|arthur)"  # "blocked on arthur" idiom (Lark P-Lark-99 stage text)
    r"|[待等]\s*arthur|arthur\s*(?:拍板|裁定|disposition|答|answer)|待\s*arthur",
    re.I)
# Answer-IN-HAND override (Finch 2026-06-14, dogfood-found): "Arthur answered ..." / "arthur-answered-REVIVE" /
# "arthur ... answer-absorbed/received" means the answer is ALREADY IN → the row is ACTIONABLE, not blocked.
# Without this, STAGE_ARTHUR_BLOCKED's `arthur[\s_-]*answer` / `arthur\s*answer` matched the PAST tense
# "answered" the same as the pending "await arthur answer" → 3 finch WPTs whose Arthur answer was in (P0
# REVIVE / generative-3D / upward-friction) were mis-classified arthur-unwakeable → the WAG went gentle and
# never pulsed them to advance, so they lingered. This is the inverse of the EP-stall mis-attribution: there
# own-work was mis-marked blocked; here ANSWERED-work was. Checked BEFORE the arthur-blocked verdict.
STAGE_ARTHUR_ANSWERED = re.compile(
    r"arthur[\s_-]*answered|arthur[\s_-]*answer[\s_-]*(?:absorbed|received|in\b|done|landed)"
    r"|arthur[\s_-]*(?:已[\s_-]*)?(?:答覆|回答|答|回)",   # 中文: Arthur答/回答/答覆 = answered (in-hand)
    re.I)
# a STILL-PENDING wait is flagged by an await/待/等/pending marker; its presence means a bare "答/answer"
# is the awaiting sense ("待 Arthur 答"), not the answered sense — so the answered-override must NOT fire.
_STAGE_AWAIT_PREFIX = re.compile(r"await|awaiting|pending|[待等]", re.I)


def _arthur_blocked(stage_label):
    """arthur-blocked by STAGE TEXT, unless the text says the Arthur answer is already IN-HAND
    (answered/absorbed/received / 中文 Arthur答·回答) AND no await/待/pending marker flags a still-open wait.
    'Arthur answered ...' / 'arthur-answered-REVIVE' / '...Arthur答, 多-pulse' = actionable, not pending."""
    if not STAGE_ARTHUR_BLOCKED.search(stage_label):
        return False
    if STAGE_ARTHUR_ANSWERED.search(stage_label) and not _STAGE_AWAIT_PREFIX.search(stage_label):
        return False
    return True
# other-pane gate expressed in STAGE TEXT (not via an explicit blocker-child row): e.g. fig1
# 「待 Aster view_image gate」. routed-to-agent so WAG pulses that pane, not the catch-22'd owner.
STAGE_AGENT_BLOCKED = re.compile(
    rf"(?:await|awaiting|[待等])[\s_-]*({_AGENT_RE})\b"
    rf"|({_AGENT_RE})\s*(?:gate|review|裁定|拍板|re-?gate)"
    # `blocked-on-<agent>` idiom (Lark lark-116 stage "blocked-on-finch-extractor"; BH.WAG regression
    # 24040: was unmatched → mis-classified actionable → Lark catch-22-pulsed while blocked on Finch).
    rf"|block(?:ed)?[\s_-]*on[\s_-]*({_AGENT_RE})\b",
    re.I)
# Agent-gate RESOLVED override (Finch.DetectorContextAudit 2026-06-15, empirically confirmed): the agent-path
# analog of STAGE_ARTHUR_ANSWERED. "Aster gate PASSED / 通過 Aster review / Aster re-gate done" means the
# agent gate is CLEARED → the row is actionable, NOT routed-to-agent. Without this, STAGE_AGENT_BLOCKED matched
# a RESOLVED gate the same as a pending "await Aster gate" → owner silently un-pulsed while it had actionable
# work (this was the "WAG 判定 aster 怪怪的→送 prompt 異常": any stage mentioning a resolved Aster gate/review
# read as blocked-on-aster). Mirrors the answered-vs-await guard: fires only with a resolved marker AND no
# await/待 prefix.
STAGE_AGENT_RESOLVED = re.compile(
    rf"({_AGENT_RE})[\s_-]*(?:re-?)?(?:gate|review)[\s_-]*(?:pass(?:ed)?|done|cleared|通過|完成|過了|ok)\b"
    rf"|(?:pass(?:ed)?|cleared|通過|完成|過了)[\s_-]*({_AGENT_RE})[\s_-]*(?:re-?)?(?:gate|review)",
    re.I)


def _agent_blocked_match(stage_label):
    """STAGE_AGENT_BLOCKED match, unless a resolved-agent-gate marker says the gate is CLEARED (and no
    await/待/pending prefix flags a still-open wait). Returns the BLOCKED match object (so callers keep their
    blocker-group extraction) or None. Mirrors `_arthur_blocked`'s answered-override for the agent path."""
    m = STAGE_AGENT_BLOCKED.search(stage_label)
    if not m:
        return None
    if STAGE_AGENT_RESOLVED.search(stage_label) and not _STAGE_AWAIT_PREFIX.search(stage_label):
        return None
    return m
STAGE_COND_BLOCKED = re.compile(
    # premature / gated-on / await-N-land + the GENERAL idiom `blocked-await-<condition>` (e.g.
    # blocked-await-db_registry-quiescence) and quiescence/quiesce. Arthur/icd waits are caught FIRST
    # by STAGE_ARTHUR_BLOCKED, so a remaining `blocked-await-*` here is a non-Arthur condition wait.
    r"blocked[\s_-]*premature|premature[\s_-]*await|gated[\s_-]*on|blocked[\s_-]*gated"
    r"|await[\s_-]*\d[\s_-]*(?:to|-)?\d*[\s_-]*land|await[\s_-]*1[\s_-]*2[\s_-]*land"
    r"|blocked[\s_-]*await|quiescen|quiesce",
    re.I)
COLS = ["id", "parent", "label", "stage", "current", "total", "status", "owner",
        "writer", "agent", "complaint_reason", "appeal_to",
        # Aster-383 Q4=A step2: extend to the structured depends_on/condition cols (positional align:
        # evidence_path=12, git_commit=13, receipt_target=14, tag=15, depends_on=16, condition=17).
        # _load_rows read-pads short rows to "" so pre-existing 12/16-col rows stay safe.
        "evidence_path", "git_commit", "receipt_target", "tag", "depends_on", "condition"]


def _load_rows(tsv: Path) -> list[dict]:
    rows = []
    if not tsv.is_file():
        return rows
    for ln in tsv.read_text(encoding="utf-8", errors="replace").splitlines():
        if not ln or ln.startswith("#"):
            continue
        parts = ln.split("\t")
        if len(parts) < 8:
            continue
        row = {COLS[i]: (parts[i] if i < len(parts) else "") for i in range(len(COLS))}
        rows.append(row)
    return rows


def _is_active(row: dict) -> bool:
    return not DONE_LIKE.match((row.get("status") or "").strip())


def _depends_blocked(row: dict, by_id: dict) -> list[str]:
    """Aster-383 Q4=A step2 structured DAG edge: return the list of upstream ids in this row's
    `depends_on` (comma-sep) that are PRESENT on the board and NOT terminal (done-like). An upstream
    that is ABSENT counts as satisfied (done rows get pruned; fail-open so a pruned/typo'd upstream
    never permanently wedges a downstream). Empty list = depends satisfied → not depends-blocked."""
    dep = (row.get("depends_on") or "").strip()
    if not dep:
        return []
    pending = []
    for up in (u.strip() for u in dep.split(",")):
        if not up or up == row.get("id"):
            continue
        urow = by_id.get(up)
        if urow is not None and not DONE_LIKE.match((urow.get("status") or "").strip()):
            pending.append(up)
    return pending


def _to_int(v: object) -> int:
    try:
        return int(str(v).strip())
    except Exception:
        return 0


def _row_stage_blocked(row: dict) -> bool:
    """True if a row is itself blocked — by explicit status=blocked, or its own stage/label marking
    an arthur/other-agent/condition block. Used so a parent whose ONLY self-owned children are
    themselves blocked is not mis-classified `actionable` (the catch-22 recurrence: a blocked child
    kept the parent pulsing). Arthur 2026-06-04 fix."""
    if (row.get("status") or "").strip().lower() == "blocked":
        return True
    sl = (row.get("stage") or "") + " " + (row.get("label") or "")
    return bool(_arthur_blocked(sl) or _agent_blocked_match(sl)
                or STAGE_COND_BLOCKED.search(sl) or CONDITION_MARKER.search(sl))


def classify_wpt(wpt_id: str, agent: str, rows: list[dict]) -> dict:
    """Core class + finch-401 Q1=C layer-2 own-domain skeptic marker. The class itself is decided by
    _classify_core (unchanged, GIGO-trusts the agent's self-reported attribution by design). The marker
    does NOT change the class — it attaches `own_domain_verify` when the agent OWNS a row yet it classified
    as blocked-on-another / condition-gated, i.e. the EP-10h-stall mis-attribution shape (Lark owned
    FraudGTTerminalMonitor but wrote stage=blocked-on-Aster → routed-to-agent → cruise-clear idle all night).
    It inserts a doubt point that the cruise-clear self-check (layer 1) must resolve before declaring idle."""
    res = _classify_core(wpt_id, agent, rows)
    if res.get("class") in ("routed-to-agent", "condition-gate"):
        row = next((r for r in rows if r.get("id") == wpt_id), None)
        if row and (row.get("owner") or "").strip().lower() == agent.strip().lower():
            res["own_domain_verify"] = True
            res["own_domain_note"] = ("you OWN this row yet it classified blocked-on-other/condition — confirm "
                                      "it is not your own body-domain infra/repair before treating it as waiting")
    return res


def _classify_core(wpt_id: str, agent: str, rows: list[dict]) -> dict:
    agent = agent.lower()
    by_id = {r["id"]: r for r in rows}
    children = [r for r in rows if (r.get("parent") or "") == wpt_id]
    active_children = [c for c in children if _is_active(c)]
    # a self-owned child only signals "actionable" if it is NOT itself blocked (else parent inherits
    # the child's block instead of being kept pulsing by it).
    self_child = any((c.get("owner") or "").lower() == agent and not _row_stage_blocked(c)
                     for c in active_children)
    arthur_child = any((c.get("owner") or "").lower() == "arthur" for c in active_children)
    other_pane_child = any((c.get("owner") or "").lower() in (LIVE_PANES - {agent})
                           for c in active_children)
    row = by_id.get(wpt_id)
    # A WPT whose OWN row is done/superseded/consumed/archived/rejected is FINISHED — neither blocked nor
    # actionable. Without this early return it fell through to arthur-unwakeable (a lingering active arthur
    # child) or the conservative `actionable` default, so an unpruned done row left in the directed_workset
    # produced spurious "blocked-on-unwakeable" / advance pulses on an already-done WPT (mem25256/25208
    # 根因=done未prune; I closed 6 such stale rows manually mem25286). Defense-in-depth on top of pruning.
    # BH.WAG.DoneWPTBlockedOnUnwakeable.Finch 2026-06-11.
    if row and DONE_LIKE.match((row.get("status") or "").strip()):
        return {"id": wpt_id, "class": "done",
                "reason": f"row status={(row.get('status') or '').strip()} (finished — not blocked, not actionable)"}
    # Aster-383 Q4=A step2 structured depends-gate (precedence just under done): a row whose declared
    # upstream depends_on is not yet terminal is NOT ready — classify condition-gate so it is suppressed
    # from the actionable pulse until upstream lands (the WPT-DAG unblock edge, now a motor not just
    # persona text). Upstream→terminal (or pruned) removes it from `pending` → row becomes actionable.
    if row:
        _dep_pending = _depends_blocked(row, by_id)
        if _dep_pending:
            _cond = (row.get("condition") or "").strip()
            return {"id": wpt_id, "class": "condition-gate",
                    "reason": f"depends-gate: upstream not terminal [{', '.join(_dep_pending)}]"
                              + (f"; condition: {_cond}" if _cond else "")}
    cur = _to_int(row.get("current")) if row else 0
    tot = _to_int(row.get("total")) if row else 0
    stage_label = ((row.get("stage") or "") + " " + (row.get("label") or "")) if row else ""
    cond_gate = bool(row) and cur < tot and bool(CONDITION_MARKER.search(stage_label))

    # WAG attribution backstop (BH.WAG.BlockedOnPeerFalsePulseRegression, Aster 2026-06-06 root-2): attribute
    # by the node's OWN owner. A row that landed in `agent`'s workset but is owned by a DIFFERENT live pane
    # (and not appealed to `agent`) is that pane's work — route to it, never false-pulse `agent` as actionable
    # via a mis-set agent-hint or a cross-owner parent tree. Defense-in-depth on top of the state-query
    # owner/appeal_to attribution fix.
    if row:
        row_owner = (row.get("owner") or "").lower()
        row_appeal = (row.get("appeal_to") or "").lower()
        if row_owner and row_owner != agent and row_owner in LIVE_PANES and row_appeal != agent:
            return {"id": wpt_id, "class": "routed-to-agent",
                    "reason": f"row owned by another live pane '{row_owner}' (attribute by own owner, not agent-hint)"}

    # Priority: self-actionable child first (owner has direct work) → actionable.
    if self_child:
        return {"id": wpt_id, "class": "actionable", "reason": "has active child owned by self"}
    # The WPT's OWN status=blocked is authoritative (P-Lark-99 / Finch-224 catch-22 recurrence): the
    # owner explicitly declared the row un-advanceable, so it must NOT fall through to the conservative
    # `actionable` default and re-trigger the harsh cruise prompt. Previously only a CHILD's status=blocked
    # was honored (via _row_stage_blocked), never the row's own — so 3 EP rows set status=blocked
    # stage="BLOCKED on Arthur" appeal_to=aster were mis-classified actionable. Classify by appeal_to +
    # stage so WAG still logs WHY it went gentle. (No self-actionable child reached here.)
    if row and (row.get("status") or "").strip().lower() == "blocked":
        appeal = (row.get("appeal_to") or "").strip().lower()
        if appeal == "arthur" or _arthur_blocked(stage_label):
            return {"id": wpt_id, "class": "arthur-unwakeable",
                    "reason": "status=blocked, appeal_to=arthur / arthur stage idiom"}
        if appeal in (LIVE_PANES - {agent}):
            return {"id": wpt_id, "class": "routed-to-agent",
                    "reason": f"status=blocked, appeal_to={appeal} (wakeable block_owner)"}
        m_blk = STAGE_AGENT_BLOCKED.search(stage_label)
        if m_blk:
            blocker = (m_blk.group(1) or m_blk.group(2) or m_blk.group(3) or "").lower()
            if blocker and blocker != agent:
                return {"id": wpt_id, "class": "routed-to-agent",
                        "reason": f"status=blocked, stage await-{blocker} (wakeable block_owner)"}
        return {"id": wpt_id, "class": "condition-gate",
                "reason": "status=blocked, no wakeable target identified (generic non-wakeable wait)"}
    if arthur_child:
        return {"id": wpt_id, "class": "arthur-unwakeable",
                "reason": "active child owned by arthur (no pane/sendkey path)"}
    if other_pane_child:
        return {"id": wpt_id, "class": "routed-to-agent",
                "reason": "active child owned by another live pane (wakeable block_owner)"}
    if cond_gate:
        return {"id": wpt_id, "class": "condition-gate",
                "reason": f"usage/condition row {cur}/{tot} (unblocks on metric, no wakeable agent)"}
    # Stage-text block markers (Aster 2026-06-03 route-repair): status=active but stage says blocked.
    _stage_txt = ((row.get("stage") if row else "") or "")[:60]
    if _arthur_blocked(stage_label):
        return {"id": wpt_id, "class": "arthur-unwakeable",
                "reason": f"stage marked blocked-on-arthur/icd: {_stage_txt}"}
    m_agent = _agent_blocked_match(stage_label)
    if m_agent:
        blocker = (m_agent.group(1) or m_agent.group(2) or m_agent.group(3) or "").lower()
        if blocker and blocker != agent:  # awaiting another live pane → that pane is the wakeable owner
            return {"id": wpt_id, "class": "routed-to-agent",
                    "reason": f"stage marked await-{blocker} (wakeable block_owner): {_stage_txt}"}
    if STAGE_COND_BLOCKED.search(stage_label):
        return {"id": wpt_id, "class": "condition-gate",
                "reason": f"stage marked premature/gated/await-land: {_stage_txt}"}
    # No identifiable unwakeable blocker → conservative default: actionable (owner gets pulsed).
    return {"id": wpt_id, "class": "actionable",
            "reason": "no unwakeable blocker identified (conservative default)"}


def classify_workset(agent: str, workset_csv: str) -> dict:
    workset = [w.strip() for w in (workset_csv or "").split(",") if w.strip() and w.strip() != "none"]
    rows = _load_rows(TSV)
    per_wpt = [classify_wpt(w, agent, rows) for w in workset]
    # Exclude FINISHED (done) WPTs from the block determination: a done row is neither blocked nor
    # actionable, so it must neither be counted toward fully_blocked nor, by its mere presence, keep the
    # owner pulsed to "advance" it. fully_blocked is judged on the ACTIVE (non-done) subset only. All-done
    # workset → active empty → not fully_blocked (caller idle-acquires via active_count=0, never spurious).
    active_wpt = [p for p in per_wpt if p["class"] != "done"]
    blocked_classes = {"arthur-unwakeable", "routed-to-agent", "condition-gate"}
    fully_blocked = bool(active_wpt) and all(p["class"] in blocked_classes for p in active_wpt)
    classes = sorted({p["class"] for p in per_wpt})
    # finch-401 Q1=C layer-2: own-domain rows the agent claims are blocked-on-other/condition. The
    # cruise-clear prompt (layer 1) must make the owner justify EACH of these before declaring idle —
    # an own-body-domain infra/repair row mis-attributed as "waiting on someone" is the stall pattern.
    own_domain_verify_ids = [p["id"] for p in per_wpt if p.get("own_domain_verify")]
    return {"fully_blocked": fully_blocked, "agent": agent, "classes": classes, "per_wpt": per_wpt,
            "active_count": len(active_wpt), "done_count": len(per_wpt) - len(active_wpt),
            "own_domain_verify_ids": own_domain_verify_ids,
            "own_domain_verify": bool(own_domain_verify_ids)}


def _self_test() -> bool:
    import tempfile
    passed = failed = 0

    def ck(name, got, want):
        nonlocal passed, failed
        if got == want:
            print(f"  PASS {name}"); passed += 1
        else:
            print(f"  FAIL {name}: got {got!r} want {want!r}"); failed += 1

    def run(agent, ws, tsv_text):
        with tempfile.NamedTemporaryFile("w", suffix=".tsv", delete=False) as f:
            f.write(tsv_text); path = f.name
        os.environ["WAG_WPT_TSV"] = path
        global TSV
        TSV = Path(path)
        r = classify_workset(agent, ws)
        os.unlink(path)
        return r

    hdr = "# id\tparent\tlabel\tstage\tcurrent\ttotal\tstatus\towner\twriter\tagent\tcr\tat\n"

    # 1. condition-gate row (A2A 0/3) → fully_blocked
    t = hdr + "BH.A2A.X\tBH.A2A\tA2A gate\tusage-accumulation 0/3 dogfood\t0\t3\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.A2A.X", t)
    ck("condition-gate fully_blocked", r["fully_blocked"], True)
    ck("condition-gate class", r["per_wpt"][0]["class"], "condition-gate")

    # 1b. stage-text blocked (Aster 2026-06-03): status=active but stage marks blocked → fully_blocked
    t = (hdr
         + "EP.R.A\t-\tlabel\tblocked-await-arthur-answer-lark92\t0\t1\tactive\tlark\tlark\tlark\t\t\n"
         + "EP.R.B\t-\tlabel\tblocked-premature-await-1-2-land\t0\t1\tactive\tlark\tlark\tlark\t\t\n")
    r = run("lark", "EP.R.A,EP.R.B", t)
    ck("stage-text blocked fully_blocked", r["fully_blocked"], True)
    ck("stage await-arthur → arthur-unwakeable", r["per_wpt"][0]["class"], "arthur-unwakeable")
    ck("stage premature → condition-gate", r["per_wpt"][1]["class"], "condition-gate")
    # 1b-reg. BH.WAG regression 24040: status=blocked + stage "blocked-on-<agent>" idiom (Lark lark-116
    # "blocked-on-finch-extractor") must be routed-to-agent, NOT mis-classified actionable → catch-22 pulse.
    t = (hdr
         + "ep.mf.workflow.lark\t-\tparent C3-blocked-on-finch\tC3C2-blocked-on-finch-extractor(routed)\t2\t4\tblocked\tlark\tlark\tlark\t\t\n")
    r = run("lark", "ep.mf.workflow.lark", t)
    ck("blocked-on-agent idiom fully_blocked", r["fully_blocked"], True)
    ck("blocked-on-finch → routed-to-agent", r["per_wpt"][0]["class"], "routed-to-agent")
    # 1c. one actionable among blocked → NOT fully_blocked (conservative bias preserved)
    t2 = (hdr
          + "EP.R.A\t-\tlabel\tblocked-await-arthur-answer\t0\t1\tactive\tlark\tlark\tlark\t\t\n"
          + "EP.R.C\t-\tlabel\tdesign-doc-in-progress\t0\t1\tactive\tlark\tlark\tlark\t\t\n")
    r2 = run("lark", "EP.R.A,EP.R.C", t2)
    ck("one actionable → not fully_blocked", r2["fully_blocked"], False)

    # 1d. CHINESE arthur idiom + other-pane stage-gate (Arthur 2026-06-04 repeated-pulse fix)
    t = (hdr
         + "BH.Z1\t-\tlabel\t待 Arthur Q2/Q3 disposition 裁定\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.Z2\t-\tlabel\tequation-pass done; 待 Aster view_image gate 裁定\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.Z1,BH.Z2", t)
    ck("中文 await-arthur + await-aster fully_blocked", r["fully_blocked"], True)
    ck("中文 待 Arthur → arthur-unwakeable", r["per_wpt"][0]["class"], "arthur-unwakeable")
    ck("中文 待 Aster → routed-to-agent", r["per_wpt"][1]["class"], "routed-to-agent")
    # 1e. await-self must NOT route (finch awaiting finch = actionable, conservative)
    t = hdr + "BH.S1\t-\tlabel\t待 Finch impl\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.S1", t)
    ck("await-self not routed (actionable)", r["per_wpt"][0]["class"], "actionable")

    # 1f. row's OWN status=blocked is authoritative (P-Lark-99 recurrence). Lark's exact case:
    #     3 EP rows status=blocked, stage="BLOCKED on Arthur P-Lark-99", appeal_to=aster → fully_blocked.
    t = (hdr
         + "EP.Repair.1\t-\trepair1\tBLOCKED on Arthur P-Lark-99\t0\t1\tblocked\tlark\tlark\tlark\t\taster\n"
         + "EP.Repair.3\t-\trepair3\tBLOCKED on Arthur P-Lark-99\t0\t1\tblocked\tlark\tlark\tlark\t\taster\n"
         + "EP.Repair.4\t-\trepair4\tBLOCKED on Arthur P-Lark-99\t0\t1\tblocked\tlark\tlark\tlark\t\taster\n")
    r = run("lark", "EP.Repair.1,EP.Repair.3,EP.Repair.4", t)
    ck("Lark P-Lark-99 status=blocked fully_blocked", r["fully_blocked"], True)
    ck("status=blocked stage 'on Arthur' → arthur-unwakeable", r["per_wpt"][0]["class"], "arthur-unwakeable")
    # 1g. status=blocked appeal_to=aster, neutral stage → routed-to-agent (aster is wakeable block_owner)
    t = hdr + "EP.X\t-\tx\twaiting upstream\t0\t1\tblocked\tlark\tlark\tlark\t\taster\n"
    r = run("lark", "EP.X", t)
    ck("status=blocked appeal_to=aster → routed-to-agent", r["per_wpt"][0]["class"], "routed-to-agent")
    ck("status=blocked appeal_to=aster fully_blocked", r["fully_blocked"], True)
    # 1h. status=blocked, no appeal, neutral stage → condition-gate (generic non-wakeable, still blocked)
    t = hdr + "BH.Q\t-\tq\tparked\t0\t1\tblocked\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.Q", t)
    ck("status=blocked generic → condition-gate", r["per_wpt"][0]["class"], "condition-gate")
    ck("status=blocked generic fully_blocked", r["fully_blocked"], True)

    # 1i. DONE WPT handling (BH.WAG.DoneWPTBlockedOnUnwakeable; mem25256/25208 done未prune spurious pulse):
    # a done row left in the workset is class "done" + excluded from fully_blocked. done + real cond-gate →
    # fully_blocked on the ACTIVE subset; done-only → NOT fully_blocked (caller idle-acquires, active=0).
    t = (hdr
         + "BH.X.Done\t-\tlabel\tdone:shipped\t1\t1\tdone\tfinch\tfinch\tfinch\t\t\n"
         + "BH.A2A.Y\tBH.A2A\tgate\tusage-accumulation 0/3 dogfood\t0\t3\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.X.Done,BH.A2A.Y", t)
    ck("done row → class done", [p["class"] for p in r["per_wpt"] if p["id"] == "BH.X.Done"][0], "done")
    ck("done excluded, active blocked → fully_blocked", r["fully_blocked"], True)
    ck("done_count=1", r["done_count"], 1)
    t = hdr + "BH.X.D2\t-\tlabel\tdone\t1\t1\tdone\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.X.D2", t)
    ck("done-only → NOT fully_blocked (idle, not blocked)", r["fully_blocked"], False)
    ck("done-only active_count=0", r["active_count"], 0)

    # 2. arthur-unwakeable (active child owned by arthur) → fully_blocked
    t = (hdr + "BH.C.Y\tBH.C\tcanon\tawaiting\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.C.Y.Dec.Arthur\tBH.C.Y\tdecide\tawait\t0\t1\tactive\tarthur\tarthur\tarthur\t\t\n")
    r = run("finch", "BH.C.Y", t)
    ck("arthur-unwakeable fully_blocked", r["fully_blocked"], True)
    ck("arthur-unwakeable class", r["per_wpt"][0]["class"], "arthur-unwakeable")

    # 3. self-actionable child → NOT fully_blocked (owner has work)
    t = (hdr + "BH.W.Z\tBH.W\tpolicy\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.W.Z.Impl.Finch\tBH.W.Z\timplement\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.W.Z", t)
    ck("self-actionable not blocked", r["fully_blocked"], False)
    ck("self-actionable class", r["per_wpt"][0]["class"], "actionable")

    # 3b. self-owned child that is ITSELF blocked → parent NOT actionable (inherits its own stage block)
    t = (hdr + "BH.PC\t-\tparent\t待 Arthur 答 Finch-282\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.PC.Child\tBH.PC\tchild\t待 Arthur disposition\t0\t1\tblocked\tfinch\tfinch\tfinch\t\tarthur\n")
    r = run("finch", "BH.PC", t)
    ck("blocked self-child → parent not actionable", r["per_wpt"][0]["class"], "arthur-unwakeable")
    ck("blocked self-child → fully_blocked", r["fully_blocked"], True)

    # 4. routed-to-agent (active child owned by another pane) → fully_blocked (for owner)
    t = (hdr + "BH.R.Q\tBH.R\tthing\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.R.Q.PR.Aster\tBH.R.Q\treview\tpeer-review\t0\t1\tactive\taster\taster\taster\t\t\n")
    r = run("finch", "BH.R.Q", t)
    ck("routed-to-agent fully_blocked", r["fully_blocked"], True)
    ck("routed-to-agent class", r["per_wpt"][0]["class"], "routed-to-agent")

    # 5. plain actionable row (no blocker, not condition) → NOT fully_blocked
    t = hdr + "BH.P.A\tBH.P\twork\tin-progress\t1\t5\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.P.A", t)
    ck("plain actionable not blocked", r["fully_blocked"], False)

    # 6. MIXED workset: one condition-gate + one self-actionable → NOT fully_blocked (has actionable)
    t = (hdr + "BH.A2A.X\tBH.A2A\tgate\tusage-accumulation 0/3\t0\t3\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.W.Z\tBH.W\tpolicy\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.W.Z.Impl.Finch\tBH.W.Z\timpl\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.A2A.X,BH.W.Z", t)
    ck("mixed has-actionable not blocked", r["fully_blocked"], False)

    # 7. resolved blocker child (status=done) → parent actionable, NOT blocked
    t = (hdr + "BH.D.K\tBH.D\tthing\tactive\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.D.K.PR.Aster\tBH.D.K\treview\tdone\t1\t1\tdone\taster\taster\taster\t\t\n")
    r = run("finch", "BH.D.K", t)
    ck("done-child parent actionable", r["fully_blocked"], False)

    # 8. empty workset → not fully_blocked (nothing to gate)
    r = run("finch", "", hdr)
    ck("empty workset not blocked", r["fully_blocked"], False)

    # 10. explicit wakeable appeal_to beats STAGE_ARTHUR_BLOCKED text heuristic (Finch-302 blocked-on-aster
    # whose stage text tripped the arthur regex): status=blocked + appeal_to=aster → routed-to-agent, NOT
    # arthur-unwakeable. The explicit peer appeal is authoritative over stage-text guessing.
    t = (hdr + "BH.X.finch\t-\tthing\tblocked-on-aster-rereview (R-302 review idiom)\t0\t1\tblocked\tfinch\tfinch\tfinch\t\taster\n")
    r = run("finch", "BH.X.finch", t)
    ck("explicit wakeable appeal_to → routed (not arthur)", r["per_wpt"][0]["class"], "routed-to-agent")

    # 9. WAG attribution root-2 (Aster 2026-06-06): a cross-owner child that leaked into agent's workset
    # (owner=finch, agent-hint=lark) must classify routed-to-agent by its OWN owner, NOT false-actionable
    # for lark. Parent owned by lark with only that cross-owner active child → routed; whole workset blocked.
    t = (hdr + "ep.mf.lark\t-\tMF parent\tfollow-on\t2\t4\tactive\tlark\tlark\tlark\t\t\n"
         + "BH.bp.finch\tep.mf.lark\tinterp\timplementing\t1\t2\tactive\tfinch\tfinch\tlark\t\t\n")
    r = run("lark", "ep.mf.lark,BH.bp.finch", t)
    ck("cross-owner child routed by own owner", r["per_wpt"][1]["class"], "routed-to-agent")
    ck("cross-owner parent+child fully_blocked for lark", r["fully_blocked"], True)
    # 9b. but a row appealed_to the agent is still that agent's work (owner=finch, appeal_to=lark) → actionable
    t = (hdr + "BH.esc.finch\t-\tescalated\twork\t0\t1\tactive\tfinch\tfinch\tfinch\t\tlark\n")
    r = run("lark", "BH.esc.finch", t)
    ck("appealed-to agent stays actionable", r["fully_blocked"], False)

    # 10. Corvus zombie-pulse regression (2026-06-12 report; classifier predated his 06-05 revival):
    # (a) corvus-owned parent whose only open dep is a LARK child → routed-to-agent, fully_blocked
    # (don't catch-22-pulse corvus); (b) a row stage-blocked ON corvus is unactionable for its owner.
    t = (hdr + "Corvus.L201.P\t-\tparent\twaiting-rerun\t1\t2\tactive\tcorvus\tcorvus\tcorvus\t\t\n"
         + "EP.rerun.lark\tCorvus.L201.P\trerun\trunning\t0\t1\tactive\tlark\tlark\tlark\t\t\n")
    r = run("corvus", "Corvus.L201.P", t)
    ck("corvus parent w/ lark child → routed-to-agent", r["per_wpt"][0]["class"], "routed-to-agent")
    ck("corvus parent fully_blocked (no catch-22 pulse)", r["fully_blocked"], True)
    t = (hdr + "Study.fig.lark\t-\tfig\tblocked-on-corvus-review\t0\t1\tactive\tlark\tlark\tlark\t\t\n")
    r = run("lark", "Study.fig.lark", t)
    ck("blocked-on-corvus stage idiom → routed-to-agent", r["per_wpt"][0]["class"], "routed-to-agent")

    # 11. finch-401 Q1=C layer-2 own-domain skeptic marker. EP-10h-stall reproduction: lark OWNS the EP
    # row but stage/appeal says blocked-on-aster → routed-to-agent AND own_domain_verify flagged (it is
    # lark's own EP infra/repair, not aster's). A row owned by ANOTHER agent must NOT be flagged.
    t = hdr + "EP.FraudGTTerminalMonitor.lark\t-\tmonitor\tblocked-on-aster (provisioning)\t0\t1\tblocked\tlark\tlark\tlark\t\taster\n"
    r = run("lark", "EP.FraudGTTerminalMonitor.lark", t)
    ck("own-domain row → routed-to-agent (class unchanged)", r["per_wpt"][0]["class"], "routed-to-agent")
    ck("own-domain row → own_domain_verify flagged", r["per_wpt"][0].get("own_domain_verify"), True)
    ck("own-domain verify surfaced in workset", r["own_domain_verify"], True)
    ck("own-domain verify id listed", r["own_domain_verify_ids"], ["EP.FraudGTTerminalMonitor.lark"])
    # other-agent-owned row routed for lark → NOT own-domain (it is genuinely finch's work, no false doubt)
    t = (hdr + "ep.mf.lark\t-\tMF parent\tfollow-on\t2\t4\tactive\tlark\tlark\tlark\t\t\n"
         + "BH.bp.finch\tep.mf.lark\tinterp\timplementing\t1\t2\tactive\tfinch\tfinch\tlark\t\t\n")
    r = run("lark", "ep.mf.lark,BH.bp.finch", t)
    bp = [p for p in r["per_wpt"] if p["id"] == "BH.bp.finch"][0]
    ck("other-agent-owned routed row → NOT own_domain_verify", bp.get("own_domain_verify"), None)
    # own-domain condition-gate (VRAM/usage shaped but owner-repairable) → flagged too
    t = hdr + "BH.A2A.finch\tBH.A2A\tgate\tusage-accumulation 0/3 dogfood\t0\t3\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.A2A.finch", t)
    ck("own-domain condition-gate → own_domain_verify flagged", r["per_wpt"][0].get("own_domain_verify"), True)
    # own-domain ACTIONABLE row → not blocked, no verify marker (only fires on routed/condition)
    t = hdr + "BH.P.finch\tBH.P\twork\tin-progress\t1\t5\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.P.finch", t)
    ck("own-domain actionable → no verify marker", r["per_wpt"][0].get("own_domain_verify"), None)

    # 12. answer-IN-HAND override (Finch 2026-06-14, dogfood-found): "Arthur answered ..." = actionable,
    # NOT arthur-unwakeable — the WAG must pulse it to advance. But a genuine "await arthur" stays blocked.
    t = (hdr
         + "BH.up.finch\t-\tup\tArthur answered P-finch-375: implement A+C\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.p0.finch\t-\tp0\tarthur-answered-REVIVE-un-deprioritized-finch-self-schedules\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.up.finch,BH.p0.finch", t)
    ck("'Arthur answered' → actionable (not arthur-blocked)", r["per_wpt"][0]["class"], "actionable")
    ck("'arthur-answered-REVIVE' → actionable", r["per_wpt"][1]["class"], "actionable")
    ck("answered rows → not fully_blocked", r["fully_blocked"], False)
    t = hdr + "BH.aw.finch\t-\taw\tawait arthur Q2 disposition\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.aw.finch", t)
    ck("genuine 'await arthur' STILL arthur-unwakeable", r["per_wpt"][0]["class"], "arthur-unwakeable")
    # explicit appeal_to=arthur still wins even if stage says 'answered' (authoritative owner declaration)
    t = hdr + "BH.x.finch\t-\tx\tarthur answered but parking\t0\t1\tblocked\tfinch\tfinch\tfinch\t\tarthur\n"
    r = run("finch", "BH.x.finch", t)
    ck("status=blocked appeal_to=arthur wins over 'answered' text", r["per_wpt"][0]["class"], "arthur-unwakeable")
    # 12b. 中文 answered (Skill365 dogfood case): label '...（Arthur答, 多-pulse)' = answered → actionable;
    # but '待 Arthur 答' (await prefix) stays blocked.
    t = hdr + "BH.sk.finch\t-\t拆 15 oversized SKILL.md (Arthur答, 多-pulse)\tL2-to-L3-extracting\t1\t3\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.sk.finch", t)
    ck("中文 'Arthur答' (answered) → actionable", r["per_wpt"][0]["class"], "actionable")
    t = hdr + "BH.wait.finch\t-\twait\t待 Arthur 答 Q2\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.wait.finch", t)
    ck("中文 '待 Arthur 答' (await) → STILL arthur-unwakeable", r["per_wpt"][0]["class"], "arthur-unwakeable")

    # 13. agent-gate RESOLVED override (Finch.DetectorContextAudit 2026-06-15, empirically-confirmed bug):
    # a status=active row whose stage says an agent gate is PASSED/done is actionable, NOT routed-to-agent —
    # the agent-path analog of the 'Arthur answered' override. A genuine pending 'await Aster gate' stays routed.
    t = (hdr
         + "BH.rg.finch\t-\tlabel\tAster gate PASSED, now implementing\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.rv.finch\t-\tlabel\t通過 Aster review，實作中\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.rgd.finch\t-\tlabel\tAster re-gate done, coding\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.rg.finch,BH.rv.finch,BH.rgd.finch", t)
    ck("'Aster gate PASSED' → actionable (not routed)", r["per_wpt"][0]["class"], "actionable")
    ck("中文 '通過 Aster review' → actionable", r["per_wpt"][1]["class"], "actionable")
    ck("'Aster re-gate done' → actionable", r["per_wpt"][2]["class"], "actionable")
    ck("resolved-gate rows → not fully_blocked", r["fully_blocked"], False)
    # genuine pending agent gate STILL routes (override must not over-fire)
    t = hdr + "BH.pg.finch\t-\tpend\t待 Aster gate 裁定\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.pg.finch", t)
    ck("genuine '待 Aster gate' → STILL routed-to-agent", r["per_wpt"][0]["class"], "routed-to-agent")
    # resolved marker BUT an await/待 prefix also present → await wins (stays routed; conservative)
    t = hdr + "BH.mix.finch\t-\tmix\tAster review done; 待 Lark rebuild\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
    r = run("finch", "BH.mix.finch", t)
    ck("resolved+await-marker → await wins (routed, conservative)", r["per_wpt"][0]["class"], "routed-to-agent")
    # child whose stage says gate passed → NOT blocked → parent actionable via self-child
    t = (hdr
         + "BH.par.finch\t-\tparent\tcoordinating\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n"
         + "BH.par.c.finch\tBH.par.finch\tchild\tAster gate passed, implementing\t0\t1\tactive\tfinch\tfinch\tfinch\t\t\n")
    r = run("finch", "BH.par.finch", t)
    ck("resolved-gate child → parent actionable (self-child)", r["per_wpt"][0]["class"], "actionable")

    print(f"=== self-test: {passed} passed / {failed} failed ===")
    return failed == 0


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in ("--self-test", "self-test"):
        sys.exit(0 if _self_test() else 1)
    if len(sys.argv) < 3:
        print("usage: wag-workset-block-classify.py <agent> <workset-csv> | --self-test", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(classify_workset(sys.argv[1], sys.argv[2]), ensure_ascii=False))
