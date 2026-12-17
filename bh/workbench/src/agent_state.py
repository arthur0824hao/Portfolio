"""Agent state module — shared logic for idle detection, duration tracking, countdown.

Used by server.py seats_state endpoint. Extracted to enable independent testing
and reuse by CLI sensors.
"""
from pathlib import Path
import os
import subprocess
import re
import time
import json
from datetime import datetime

# Finch 2026-06-22 (Arthur「為什麼全 working 0s? 計時器也能壞?」): WORK_ROOT was hardcoded to the
# pre-node-x-cutover path /datas/node-x/... which NO LONGER EXISTS. Every derived path (STATE_DIR /
# SLOTS_FILE / WAG_LOG) then pointed at a dead mount → track_duration's wag-<name>.state never exists →
# prev_state always "" ≠ cur_state → prev_epoch reset to now every poll → elapsed=0 → "0s" forever (and
# the write OSError'd silently). It also broke per-agent cadence (SLOTS_FILE missing → defaults) and
# WAG-cache idle (WAG_LOG missing → live-tmux fallback every tick). Resolve dynamically: env override →
# else this file's own location (Work/.bh/Workbench/website/backend/agent_state.py → parents[4]=Work).
WORK_ROOT = Path(os.environ.get("WORK_ROOT") or Path(__file__).resolve().parents[4])
STATE_DIR = WORK_ROOT / ".bh" / "sentinel-state"
SLOTS_FILE = WORK_ROOT / ".bh" / "config" / "agent-slots.yaml"
WAG_SETTINGS_FILE = WORK_ROOT / ".bh" / "policies" / "wag-runtime-settings.yaml"
WAG_LOG = WORK_ROOT / ".bh" / "sentinel-log" / "workbench-autonomic-governor.log"
# The governor (wag-standalone-tick-loop, ~60s) writes the AUTHORITATIVE per-agent timer here:
# each agent's {cadence, elapsed} as computed by the governor's OWN countdown base. Reading this
# (then adding the file's age to advance elapsed) yields the SAME next-fire the governor will act
# on — Arthur 2026-06-30「WB.next 讀哪個? 直接讀真正的 timer」. Previously calc_countdown RE-derived
# elapsed from wag-<name>.last/idle_entered_at with a parallel formula → drift from the governor's
# real timer. This file is the single source.
GOVERNOR_JSON = WORK_ROOT / ".bh" / "sentinel-state" / "workbench-autonomic-governor.json"


def _load_shared_wpt_actionability():
    path = WORK_ROOT / ".bh" / "scripts" / "wpt" / "actionability.py"
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("bh_wpt_actionability_shared", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    except Exception:
        return None


_WPT_ACTIONABILITY = _load_shared_wpt_actionability()


def wpt_projection(path: Path | None = None, *, agent_names: list[str] | None = None) -> dict | None:
    """Return the canonical batch projection used by the Seats surface."""
    if _WPT_ACTIONABILITY is None:
        return None
    try:
        board = path or (WORK_ROOT / ".bh" / "sentinel-state" / "aster-active-plans.tsv")
        return _WPT_ACTIONABILITY.project(board, agent_names=agent_names)
    except Exception:
        return None

# A row may be active in the ledger yet deliberately non-executable until a
# future recheck.  Every consumer that drives WAG/Seats must keep this separate
# from actionable work, otherwise a scheduled row creates a false directed wake.
_NONEXECUTABLE_WPT_TIME_GATE = re.compile(
    r"(?:^|[-_ ])(?:scheduled|not[-_ ]before)(?:$|[-_ ])",
    re.I,
)


def wpt_row_is_actionable(fields: list[str], projection: dict | None = None) -> bool:
    """Return whether one TSV WPT row is executable now for Seats/WAG display.

    `active` is ledger liveness, not proof that the row may run now.  In
    particular, scheduled/not-before rows remain backlog until their owner
    performs the declared recheck and changes the row's stage/condition.
    """
    if _WPT_ACTIONABILITY is not None:
        try:
            current_projection = projection or _WPT_ACTIONABILITY.project_rows([fields])
            row_id = str(fields[0]).strip() if fields else ""
            result = current_projection.get("evaluated", {}).get(row_id)
            return bool(result and result.get("actionable"))
        except Exception:
            pass

    def field(index: int) -> str:
        return str(fields[index]).strip().lower() if len(fields) > index else ""

    stage = field(3)
    status = field(6)
    tag = field(15)
    condition = field(17)
    if not re.match(r"^(active|pending|working)$", status):
        return False
    if stage.startswith("done"):
        return False
    if _NONEXECUTABLE_WPT_TIME_GATE.search(stage) or _NONEXECUTABLE_WPT_TIME_GATE.search(condition):
        return False
    allowed_answer = re.search(r"(^|[ _-])(arthur-answered|answer-absorbed|answer-in-hand|arthur-answer-received)", stage)
    blocked_stage = re.search(r"(^|[ _-])(blocked-on|blocked-await|blocked-by|await-arthur|awaiting-arthur|loop-holding|holding|processing-holding|delegated-to|condition-gate|usage-gated|usage-accumulation|needs-owner|dogfood|blocked-owner|rerouted|routed-to|owner-gate)", stage)
    blocked_arthur = re.search(r"[待等][ ]*arthur|arthur[ ]*(拍板|裁定|答|disposition)", stage)
    blocked_auto = re.search(r"^(ep-|long-running-)?autonomic-wait", stage)
    if not allowed_answer and (blocked_stage or blocked_arthur or blocked_auto):
        return False
    return "substantial" not in tag




def wag_cached_state(name: str, now: float, max_age: float = 90.0) -> dict | None:
    """Read only fresh canonical local Thread governor activity, never raw log tail."""
    try:
        age = now - GOVERNOR_JSON.stat().st_mtime
        if age < -5 or age > max_age:
            return None
        d = json.loads(GOVERNOR_JSON.read_text(encoding="utf-8"))
        if d.get("schema") != "bh/wag-thread-countdown/v1":
            return None
        ag = (d.get("agents") or {}).get(name, {})
        if "idle" not in ag or not ag.get("state"):
            return None
        return {"idle": bool(ag["idle"]), "pane_missing": bool(ag.get("pane_missing", False)),
                "state": ag["state"],
                "reason": "canonical-governor-cache"}
    except Exception:
        return None


def merge_pane_states(primary: dict | None, live: dict | None) -> dict:
    """Merge two fresh activity observations without downgrading busy to idle.

    Claude's prompt chrome is visible while a tool call is still running, and
    its two-sample content hash can be momentarily static.  A prompt-ready live
    sample therefore is weaker evidence than an independent canonical
    ``working``/``action-required`` observation.  Conversely, a live working
    observation upgrades an older canonical idle.  This is deliberately a
    safety lattice, not last-writer-wins.
    """
    left = dict(primary or {})
    right = dict(live or {})

    def state_of(value: dict) -> str:
        state = str(value.get("state") or "").strip().lower()
        if state:
            return state
        return "idle" if value.get("idle") is True else "working" if value.get("idle") is False else "unknown"

    # `live` is the host-aware point-of-use sample.  An explicit missing-pane
    # verdict is stronger than a cached governor `working` bit: a process that
    # no longer has a pane cannot still be rendered as live work.  The old
    # max-priority lattice let the stale `working` state win and also counted
    # the stale primary row as proof of visibility, producing Raven's
    # MISSING/WORKING contradiction in Workbench.  Preserve the live reason and
    # state (unknown/host-unreachable), but make pane absence authoritative.
    if right and right.get("pane_missing") is True:
        right_state = state_of(right)
        return {
            "idle": bool(right.get("idle", False)),
            "pane_missing": True,
            "state": right_state,
            "reason": str(right.get("reason") or "live-pane-missing"),
        }

    # For a present pane, seat-host-io has already performed the runtime-aware
    # live probe (Codex status chrome or CC two-sample/content-changing test).
    # Its explicit verdict is point-of-use truth and must not be held behind a
    # governor cache for up to 90 seconds.  That cache lag was why Raven stayed
    # WORKING after the recovered pane had visibly returned to Ready.  Keep the
    # lattice only for an inconclusive live observation.
    right_state = state_of(right)
    if right and right_state in {"idle", "working", "action-required"}:
        return {
            "idle": right_state == "idle",
            "pane_missing": False,
            "state": right_state,
            "reason": str(right.get("reason") or "live-runtime"),
        }

    priority = {"idle": 0, "unknown": 1, "host-unreachable": 1, "working": 2, "action-required": 3}
    candidates = ((state_of(left), left), (state_of(right), right))
    state, winner = max(candidates, key=lambda item: priority.get(item[0], 1))
    visible = any(value and not bool(value.get("pane_missing", False)) for _, value in candidates)
    reasons = [str(value.get("reason") or "").strip() for _, value in candidates]
    reasons = [reason for reason in reasons if reason]
    return {
        "idle": state == "idle",
        "pane_missing": not visible,
        "state": state,
        "reason": "+".join(dict.fromkeys(reasons)) or str(winner.get("reason") or "merged"),
    }


def detect_pane_state(pane: str, agent_name: str = "") -> dict:
    if not pane:
        return {"idle": True, "pane_missing": True, "state": "idle", "reason": "no-pane"}
    # Use runtime-adapter.sh if agent_name is known
    if agent_name:
        adapter = WORK_ROOT / ".bh" / "scripts" / "sensors" / "runtime-adapter.sh"
        if adapter.exists():
            try:
                import json as _json
                r = subprocess.run(
                    ["bash", str(adapter), agent_name, "--json"],
                    text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=5, check=False,
                )
                if r.stdout.strip():
                    d = _json.loads(r.stdout.strip())
                    state = d.get("state", "unknown")
                    # Finch 2026-07-02 (finch-486 Q1, Aster 必要修改「不得把 action-required 改成 idle」):
                    # action-required (codex approval prompt) is NOT idle — it defers like working. This is
                    # display-scoped (WAG wake uses pane-io.pane_looks_idle, not this fn), so treating
                    # action-required as non-idle here only fixes the seat display, not the wake decision.
                    return {
                        # Match the WAG motor's fail-closed truth: only an
                        # explicit idle verdict is idle. `unknown` must not
                        # render a healthy countdown while delivery defers.
                        "idle": state == "idle",
                        "pane_missing": state == "unknown" and d.get("reason") == "pane-not-found",
                        "state": state,
                        "reason": d.get("reason", "adapter"),
                    }
            except Exception:
                pass
    # Fallback: direct tmux capture
    try:
        cap = subprocess.run(
            ["tmux", "capture-pane", "-pt", pane, "-S", "-5"],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=2, check=False,
        )
        tail = cap.stdout or ""
    except Exception:
        return {"idle": True, "pane_missing": True, "state": "idle", "reason": "capture-failed"}

    # Check WORKING first — these signals appear ONLY while actively working. (Arthur 2026-06-19
    # "seat 顯示 idle 但你們在 working": "bypass permissions on" / "shift+tab to cycle" are PERMANENT
    # claude-code status-line chrome, present while WORKING too → they must NOT be treated as idle
    # signals, else every cc seat (finch/lark) reads IDLE even mid-turn. codex (aster) lacks those
    # strings so it was unaffected. Order = working-first, then idle, mirroring runtime-adapter.)
    working = "esc to interrupt" in tail or "esc interrupt" in tail
    if not working:
        working = bool(re.search(r'\(\d+s · [↑↓]|· [↑↓] \d', tail))
    if working:
        reason = "codex-active" if "esc to interrupt" in tail else "opencode-active" if "esc interrupt" in tail else "cc-token-counter"
        return {"idle": False, "pane_missing": False, "state": "working", "reason": reason}

    # Working ruled out → idle if a ready-prompt marker is present.
    idle_sig = "bypass permissions" in tail or "shift+tab" in tail or "Ready" in tail or "❯" in tail
    if idle_sig:
        return {"idle": True, "pane_missing": False, "state": "idle", "reason": "prompt-ready"}
    return {"idle": True, "pane_missing": False, "state": "idle", "reason": "unknown"}


def track_duration(name: str, state: str = "", now: float = 0) -> dict:
    """Persisted 3-value duration alphabet: idle | working | unknown.

    Finch.BH.SeatStateUnknownRenderedAsWorking.20260821 condition item 2: the old
    binary is_idle alphabet collapsed herdr's execution_state=unknown (pane present,
    agent column unreadable) into 'working', rendering a fabricated duration for a
    seat nobody can observe. Callers now pass the real state string; anything that
    is not idle / working / action-required lands in 'unknown' so its epoch restarts
    and the frontend can suppress the number entirely (condition item 4).
    """
    if now <= 0:
        now = time.time()
    state_f = STATE_DIR / f"wag-{name}.state"
    prev_state = ""
    prev_epoch = 0.0
    if state_f.exists():
        try:
            parts = state_f.read_text().strip().split("|")
            prev_state = parts[0]
            prev_epoch = float(parts[1]) if len(parts) > 1 else 0
        except (ValueError, OSError, IndexError):
            pass
    s = (state or "").strip().lower()
    if s == "idle":
        cur_state = "idle"
    elif s in ("", "working", "action-required"):
        cur_state = "working"
    else:
        cur_state = "unknown"
    if cur_state != prev_state:
        prev_epoch = now
        try:
            state_f.write_text(f"{cur_state}|{now}")
        except OSError:
            pass
    elapsed = int(now - prev_epoch) if prev_epoch > 0 else -1
    if elapsed < 0:
        label = "?"
    elif elapsed < 60:
        label = f"{elapsed}s"
    elif elapsed < 3600:
        label = f"{elapsed // 60}m{elapsed % 60}s"
    else:
        label = f"{elapsed // 3600}h{(elapsed % 3600) // 60}m"
    return {"duration_sec": elapsed, "duration_label": label}


def read_agent_cadence(name: str) -> dict:
    name_l = name.lower()
    cadence_idle = 0
    cadence_active = 60
    tier = ""
    if SLOTS_FILE.exists():
        try:
            slot = {}
            found = None

            def flush_slot():
                nonlocal found
                if slot.get("current", "").lower() == name_l:
                    found = dict(slot)

            for line in SLOTS_FILE.read_text().splitlines():
                if re.match(r"^\s{2}[^:\s]+:\s*$", line):
                    flush_slot()
                    slot = {}
                    continue
                m = re.match(r"^\s{4}([A-Za-z_]+):\s*(.*?)\s*(?:#.*)?$", line)
                if m:
                    slot[m.group(1)] = m.group(2).strip().strip('"').strip("'")
            flush_slot()
            if found:
                tier = found.get("tier", "")
                try:
                    cadence_idle = int(found.get("cadence_idle", cadence_idle))
                except (TypeError, ValueError):
                    cadence_idle = 0
                try:
                    cadence_active = int(found.get("cadence_active", cadence_active))
                except (TypeError, ValueError):
                    cadence_active = 60
        except Exception:
            pass
    # Mirror wag-lib/signal-proc.sh: per-seat runtime setting wins; otherwise any 主意識 seat gets
    # an automatic idle heartbeat. agent-slots cadence_idle remains a legacy/display fallback only.
    heartbeat_source = "agent-slots" if cadence_idle > 0 else "none"
    runtime_idle = read_wag_runtime_int(name_l, "heartbeat_default_seconds", 0)
    if runtime_idle > 0:
        cadence_idle = runtime_idle
        heartbeat_source = "runtime-settings"
    elif cadence_idle <= 0 and tier == "主意識":
        cadence_idle = 1800
        heartbeat_source = "tier-primary-default"
    # Arthur 2026-06-06: heartbeat-pause (seat-block ♥ button) — a paused cortex stops its idle-cadence
    # heartbeat (effective cadence_idle=0 → is_cadence_agent False → Seats shows "stopped/paused"); genuine
    # WPT/inbox wakes still happen. State: .bh/sentinel-state/heartbeat-pause.json {agents:{name:bool}}.
    heartbeat_paused = False
    try:
        import json as _json
        hb = SLOTS_FILE.parent.parent / "sentinel-state" / "heartbeat-pause.json"
        if hb.exists():
            agents = (_json.loads(hb.read_text()) or {}).get("agents", {}) or {}
            heartbeat_paused = bool(agents.get(name_l))
    except Exception:
        heartbeat_paused = False
    eff_idle = 0 if heartbeat_paused else cadence_idle
    return {"cadence_idle": eff_idle, "cadence_active": cadence_active,
            "is_cadence_agent": eff_idle > 0, "heartbeat_paused": heartbeat_paused,
            "heartbeat_capable": cadence_idle > 0, "tier": tier,
            "heartbeat_source": heartbeat_source}


def read_wag_gate_state(name: str, now: float = 0) -> dict:
    """Read global/per-seat WAG gates without conflating them with heartbeat."""
    if now <= 0:
        now = time.time()
    path = STATE_DIR / "wag-block.json"
    try:
        value = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        global_blocked = bool(value.get("blocked")) or float(value.get("resume_after_ts", 0) or 0) > now
        seat_blocked = bool((value.get("agents") or {}).get(name))
        seat_blocked = seat_blocked or float((value.get("agents_resume") or {}).get(name, 0) or 0) > now
    except (OSError, ValueError, TypeError):
        global_blocked = False
        seat_blocked = False
    return {"global": global_blocked, "seat": seat_blocked}


def heartbeat_timer_state(name: str, now: float = 0) -> dict:
    """Project the heartbeat channel's own timer, independent of WAG work."""
    if now <= 0:
        now = time.time()
    cadence = read_agent_cadence(name)
    if not cadence.get("heartbeat_capable") or cadence.get("heartbeat_paused"):
        return {"next_seconds": -1, "source": "disabled"}
    interval = int(cadence.get("cadence_idle", 0) or 0)
    if interval <= 0:
        return {"next_seconds": -1, "source": "no-cadence"}
    try:
        last_path = STATE_DIR / f"wag-{name}.last"
        last_epoch = float(last_path.read_text().strip()) if last_path.exists() else 0.0
    except (OSError, ValueError):
        last_epoch = 0.0
    remaining = interval if last_epoch <= 0 else max(0, interval - int(now - last_epoch))
    return {"next_seconds": remaining, "source": "last-file-fallback"}


def read_wag_runtime_int(section: str, key: str, fallback: int) -> int:
    if not WAG_SETTINGS_FILE.exists():
        return fallback
    try:
        in_section = False
        section_re = re.compile(rf"^\s*{re.escape(section)}\s*:")
        top_re = re.compile(r"^[^\s#][^:]*:")
        key_re = re.compile(rf"^\s*{re.escape(key)}\s*:\s*(\d+)")
        for line in WAG_SETTINGS_FILE.read_text().splitlines():
            if section_re.match(line):
                in_section = True
                continue
            if in_section and top_re.match(line):
                in_section = False
            if in_section:
                m = key_re.match(line)
                if m:
                    return int(m.group(1))
    except Exception:
        pass
    return fallback








def enrich_agent(agent: dict, now: float = 0) -> dict:
    """Add idle detection, duration, countdown to an agent dict from state-seats."""
    if now <= 0:
        now = time.time()
    name = agent.get("name", "").lower()
    pane = agent.get("pane", "")
    # The same runtime-derived capability/state feeds the seat-card switch.  Do not infer this from
    # tier text in the browser: Shrike is heartbeat-capable despite being an external/commander seat.
    _cadence_state = read_agent_cadence(name)
    agent["heartbeat_capable"] = bool(_cadence_state.get("heartbeat_capable"))
    agent["heartbeat_paused"] = bool(_cadence_state.get("heartbeat_paused"))
    _wag_gate = read_wag_gate_state(name, now)
    agent["wag_global_blocked"] = bool(_wag_gate.get("global"))
    agent["wag_seat_blocked"] = bool(_wag_gate.get("seat"))
    _heartbeat_timer = heartbeat_timer_state(name, now)
    agent["heartbeat_next_seconds"] = int(_heartbeat_timer.get("next_seconds", -1))
    agent["heartbeat_timer_source"] = str(_heartbeat_timer.get("source", "unavailable"))
    # WAG snapshots carry this explicitly; fallback state-seats still needs the same semantic so
    # cadence=0 renders as event-driven rather than as a missing heartbeat during a log gap.
    if not agent.get("wake_mode"):
        agent["wake_mode"] = "scheduled" if _cadence_state.get("heartbeat_capable") else "event-driven"

    # P-Finch-193 Q1=A: prefer fresh WAG-cached idle (no subprocess, no tmux contention);
    # fall back to live detect_pane_state only when the WAG log is stale/missing.
    # Arthur 2026-06-14 (「aster 一直顯示 idle」): a heartbeat-PAUSED cortex has no idle-cadence heartbeat,
    # so its WAG-cached idle is frozen/stale — the seat then shows IDLE even while the agent is Working
    # (aster=codex, runtime-adapter reported "working" but WAG-cache said idle). For paused agents use the
    # LIVE runtime-adapter so the seat reflects real state; the pause still suppresses idle-cadence pulses
    # (display decoupled from the pause). Only a few agents are paused → negligible subprocess cost.
    authoritative_state = agent.get("_authoritative_pane_state")
    if isinstance(authoritative_state, dict):
        pane_state = authoritative_state
    elif agent["heartbeat_paused"]:
        pane_state = detect_pane_state(pane, name)
    else:
        pane_state = wag_cached_state(name, now) or detect_pane_state(pane, name)
    agent["idle"] = pane_state["idle"]
    agent["pane_missing"] = pane_state.get("pane_missing", False)
    agent["idle_source"] = pane_state.get("reason", "live")
    # Finch 2026-07-02 (finch-486 Q1, Aster additive-only coord mem32422): expose raw runtime state +
    # a distinct action-required flag so WB/CLI seats show「⏳待批准」(codex approval prompt) rather than
    # hiding it as WORKING. Flows to /api/seats/state via `return agent` (whole dict serialized).
    agent["state"] = pane_state.get("state") or ("idle" if agent["idle"] else "working")
    agent["action_required"] = (agent["state"] == "action-required")
    # Woodpecker.Workbench.SeatCardLostTwoLiveSeatsAndFleetCardHidThe56hHold.20260819 stage 2/2:
    # the frontend needs a timestamp + cadence to tell "this typed state is current" from "this is
    # what we last heard before the sensor went quiet" — pass BOTH through unchanged, no inference.
    # `observed_at` = when this enrichment ran (the WAG-cache/live-probe path above already refuses
    # a governor snapshot older than its own max_age, so at the point this line runs the underlying
    # sample is already known-fresh; this timestamp lets the *client* independently judge staleness
    # against its own clock/poll cadence rather than trusting a value that was fresh when computed).
    agent["observed_at"] = int(now)
    agent["cadence_seconds"] = int(_cadence_state.get("cadence_idle") or _cadence_state.get("cadence_active") or 0)

    dur = track_duration(name, str(agent.get("state") or ""), now)
    agent["duration_sec"] = dur["duration_sec"]
    agent["duration_label"] = dur["duration_label"]

    # WAG's Thread timer is governor authority, not a cyclic WPT/inbox guess.
    # Heartbeat is a separate manually controlled surface and retains its timer.
    thread_row = {}
    try:
        generation = json.loads(GOVERNOR_JSON.read_text())
        if generation.get("schema") == "bh/wag-thread-countdown/v1":
            thread_row = generation.get("agents", {}).get(name, {})
    except (OSError, ValueError, TypeError):
        pass
    delivery = str(thread_row.get("delivery") or "thread-governor-unavailable")
    next_seconds = -1
    observed_age = now - float(thread_row.get("observed_at", 0))
    fresh_thread = bool(thread_row) and -5 <= observed_age <= 90
    if fresh_thread:
        if thread_row.get("next_seconds", -1) >= 0 and "armed_epoch" in thread_row:
            next_seconds = max(0, int(thread_row["next_seconds"]) - max(0, int(observed_age)))
        if not agent["idle"] or _wag_gate.get("global") or _wag_gate.get("seat"):
            next_seconds = -1
    else:
        delivery = "thread-governor-stale"
    has_work = fresh_thread and bool(thread_row.get("thread_pending"))
    agent["thread_pending"] = has_work
    agent["countdown_has_work"] = has_work
    agent["next_seconds"] = next_seconds
    agent["delivery"] = delivery
    agent["pulse_countdown"] = f"{next_seconds}s" if next_seconds >= 0 else delivery
    agent["_cd"] = "canonical-thread-countdown"
    agent["wag_next"] = {
        "heartbeat_schedule": {
            "enabled": bool(agent["heartbeat_capable"]) and not bool(agent["heartbeat_paused"]),
            "cadence_seconds": int(_cadence_state.get("cadence_idle") or 0),
            "next_seconds": agent["heartbeat_next_seconds"],
            "reason": agent["heartbeat_timer_source"],
        },
        "delivery_gate": {"allowed": delivery.startswith("blocked:countdown") and next_seconds >= 0,
                          "reason": delivery},
        "execution_state": agent["state"],
        "demand_state": {"kind": "Thread" if has_work else "none",
                         "directed_next_seconds": next_seconds if next_seconds >= 0 else None},
    }

    # Husk availability is an independent agent-message surface.  It must not
    # rewrite the WAG countdown or imply that the seat is disabled; WAG delivery
    # is gated only by wag-block.json in the delivery motor.
    if agent.get("husk_on") is False:
        agent["_cd"] = (agent.get("_cd", "") + ";husk=off-independent").lstrip(";")

    if SLOTS_FILE.exists() and "model" not in agent:
        try:
            in_agent = False
            for line in SLOTS_FILE.read_text().splitlines():
                if re.match(rf"^\s+current:\s*{name}\s*$", line):
                    in_agent = True
                elif in_agent and re.match(r"^\s+current:", line):
                    in_agent = False
                if in_agent:
                    for key in ("model", "runtime", "provider"):
                        m = re.match(rf"^\s+{key}:\s*(.+)", line)
                        if m:
                            agent[key] = m.group(1).strip()
        except Exception:
            pass

    return agent
