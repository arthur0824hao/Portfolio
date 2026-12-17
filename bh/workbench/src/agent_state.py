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


# Workbench -> body adapter (bh_body.py at the Workbench root; see body-interface.json).
import sys as _sys_wb
from pathlib import Path as _P_wb
_WB_ROOT = str(_P_wb(__file__).resolve().parents[2])
if _WB_ROOT not in _sys_wb.path:
    _sys_wb.path.append(_WB_ROOT)
import bh_body  # noqa: E402


def _load_shared_wpt_actionability():
    try:
        return bh_body.body_module_file("wpt_actionability", "bh_wpt_actionability_shared")
    except Exception:
        return None


_WPT_ACTIONABILITY = _load_shared_wpt_actionability()


def wpt_projection(path: Path | None = None, *, agent_names: list[str] | None = None) -> dict | None:
    """Project the current WPT registry for Seats; missing board is unknown."""
    if _WPT_ACTIONABILITY is None:
        return None
    try:
        board = path or (WORK_ROOT / ".bh" / "sentinel-state" / "wpt-registry.tsv")
        return _WPT_ACTIONABILITY.project(board, agent_names=agent_names) if board.is_file() else None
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


def governor_next_seconds(name: str, now: float, max_age: float = 90.0) -> dict | None:
    """Read the governor's real per-agent timer from workbench-autonomic-governor.json.

    Returns {next_seconds, cadence, elapsed, idle, source} advancing the governor's elapsed
    snapshot by the json's age (so the countdown ticks live between ~60s governor writes), or
    None when unavailable/stale/missing-agent so the caller falls back to local re-derivation.
    max_age=90 tolerates one missed 60s governor tick before degrading. This is the authoritative
    timer Arthur asked the seat panel to read — NOT a second parallel computation.
    """
    try:
        mtime = GOVERNOR_JSON.stat().st_mtime
    except OSError:
        return None
    age = now - mtime
    if age > max_age or age < -5:  # stale, or clock skew → don't trust
        return None
    try:
        data = json.loads(GOVERNOR_JSON.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    ag = (data.get("agents") or {}).get(name)
    if not isinstance(ag, dict) or "cadence" not in ag or "elapsed" not in ag:
        return None
    try:
        cadence = int(ag["cadence"])
        elapsed = int(ag["elapsed"]) + int(age)  # advance snapshot to "now"
    except (TypeError, ValueError):
        return None
    if cadence <= 0:
        return None
    nxt = max(0, cadence - elapsed)
    return {"next_seconds": nxt, "cadence": cadence, "elapsed": elapsed,
            "idle": bool(ag.get("idle")), "source": "governor.json", "json_age": int(age)}


def wag_cached_state(name: str, now: float, max_age: float = 90.0) -> dict | None:
    """Read activity from the generation-bound canonical governor snapshot.

    The append-only WAG log contains *per-host edge observations*.  In a split
    node-c/node-x deployment, its last line is whichever host happened to tick
    last and therefore cannot be used as shared seat truth.  The cross-host
    aggregator publishes the resolved state atomically at ``GOVERNOR_JSON``;
    this cache consumer must read that same SSoT.
    """
    try:
        age = now - GOVERNOR_JSON.stat().st_mtime
        if age < -5 or age > max_age:
            return None
        d = json.loads(GOVERNOR_JSON.read_text(encoding="utf-8"))
        ag = (d.get("agents") or {}).get(name, {})
        if "idle" not in ag:
            return None
        # Finch 2026-07-02 (finch-486 Q1): surface raw state (idle/working/action-required) from
        # governor.json; fall back to idle-bool derivation for pre-state-field ticks.
        return {"idle": bool(ag["idle"]), "pane_missing": bool(ag.get("pane_missing", False)),
                "state": ag.get("state") or ("idle" if bool(ag["idle"]) else "working"),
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
        adapter = bh_body.nerve_path("runtime-adapter")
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


def track_duration(name: str, is_idle: bool, now: float = 0) -> dict:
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
    cur_state = "idle" if is_idle else "working"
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
    governor = governor_next_seconds(name, now)
    if governor is not None:
        return {"next_seconds": int(governor["next_seconds"]), "source": governor.get("source", "governor")}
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


def calc_countdown(name: str, has_work: bool, is_idle: bool, now: float = 0) -> dict:
    if now <= 0:
        now = time.time()
    cad = read_agent_cadence(name)

    if not is_idle:
        if has_work:
            return {"pulse_countdown": "working", "next_seconds": -1, "_cd": f"working+work no-countdown cd={cad['cadence_active']}"}
        if cad["is_cadence_agent"]:
            return {"pulse_countdown": "working", "next_seconds": -1, "_cd": f"working+nowork no-countdown cadence_idle={cad['cadence_idle']}"}
        return {"pulse_countdown": "working", "next_seconds": -1, "_cd": "working+nowork+nosignal"}

    if not has_work and not cad["is_cadence_agent"] and name != "aster":
        return {"pulse_countdown": "stopped", "next_seconds": -1, "_cd": "idle+nowork+nosignal"}

    debug = f"idle={is_idle} work={has_work} cad={cad['is_cadence_agent']}"
    if name == "aster":
        if not has_work and cad["heartbeat_paused"]:
            return {"pulse_countdown": "stopped", "next_seconds": -1, "_cd": "idle+nowork+aster-heartbeat-paused"}
        cadence = read_wag_runtime_int(
            "aster",
            "directed_work_debounce_seconds" if has_work else "heartbeat_default_seconds",
            cad["cadence_active"] if has_work else 1800,
        )
        last_f = STATE_DIR / "wag-aster.last"
        last_exists = last_f.exists()
        try:
            last_ep = float(last_f.read_text().strip()) if last_exists else 0
        except (ValueError, OSError):
            last_ep, last_exists = 0, False
        # ★"立即全催"/reset-all sentinel (Arthur 2026-07-17「按了沒反應，我預期是立刻歸零」): wag-
        # control.py's reset_all() writes this file as the literal string "0" to force an immediate
        # governor delivery. A last_ep of 0 is ALSO what an agent that has never pulsed at all looks
        # like (file absent → default 0) — those two cases were indistinguishable below, so `base_ep>0`
        # was false for both and calc_countdown showed a FRESH full-cadence countdown for a just-reset
        # seat, identical to "never pulsed", instead of the immediate 0 the reset asked for. Only the
        # FILE-EXISTS-AND-IS-0 case is the sentinel; file-absent keeps its original "never pulsed" path.
        if last_exists and last_ep == 0:
            return {"pulse_countdown": "0s", "next_seconds": 0,
                    "_cd": f"{debug} type=aster-tier {'P1-directed' if has_work else 'P3-heartbeat'} reset-all-sentinel"}
        base_ep = last_ep
        idle_f = STATE_DIR / "wag-aster.idle_entered_at"
        try:
            idle_ep = float(idle_f.read_text().strip()) if idle_f.exists() else 0
        except (ValueError, OSError):
            idle_ep = 0
        if idle_ep > base_ep:
            base_ep = idle_ep
        next_s = max(0, cadence - int(now - base_ep)) if base_ep > 0 else cadence
        tier = "P1-directed" if has_work else "P3-heartbeat"
        debug += f" type=aster-tier {tier} cd={cadence} last={last_ep:.0f} idle_entered={idle_ep:.0f} base={base_ep:.0f} age={int(now-base_ep)}"
    elif cad["is_cadence_agent"]:
        cadence = cad["cadence_active"] if has_work else cad["cadence_idle"]
        last_f = STATE_DIR / f"wag-{name}.last"
        last_exists = last_f.exists()
        try:
            last_ep = float(last_f.read_text().strip()) if last_exists else 0
        except (ValueError, OSError):
            last_ep, last_exists = 0, False
        # ★"立即全催"/reset-all sentinel — see the identical comment in the aster branch above. Same
        # file-exists-and-is-0 vs file-absent distinction, same fix: a just-forced seat shows 0s, not a
        # freshly-restarted full-cadence countdown indistinguishable from "never pulsed".
        if last_exists and last_ep == 0:
            return {"pulse_countdown": "0s", "next_seconds": 0, "_cd": f"{debug} type=cadence reset-all-sentinel"}
        # Align the countdown BASE with the governor (wag.sh:272-274): for an idle cadence agent the governor
        # counts from when it WENT IDLE (wag-{name}.idle_entered_at), NOT from the last pulse. wag-{name}.last
        # only advances on an actual delivery, so it goes stale while deliveries are DEFERRED during active
        # work — then `cadence - (now - last)` underflows to 0 and the seat shows a false "next:0" that Arthur
        # reads as "WAG broken" while the governor's real timer is fine (Finch 2026-06-25, Arthur next:0 report).
        # Mirror the governor: base = max(last_pulse, idle_entered) so the displayed countdown == real next-fire.
        base_ep = last_ep
        idle_f = STATE_DIR / f"wag-{name}.idle_entered_at"
        try:
            idle_ep = float(idle_f.read_text().strip()) if idle_f.exists() else 0
        except (ValueError, OSError):
            idle_ep = 0
        if idle_ep > base_ep:
            base_ep = idle_ep
        next_s = max(0, cadence - int(now - base_ep)) if base_ep > 0 else cadence
        debug += f" type=cadence cd={cadence} last={last_ep:.0f} idle_entered={idle_ep:.0f} base={base_ep:.0f} age={int(now-base_ep)}"
    else:
        signal_f = STATE_DIR / f"wag-{name}.signal"
        last_f = STATE_DIR / f"wag-{name}.last"
        try:
            sig_ep = float(signal_f.read_text().strip()) if signal_f.exists() else 0
        except (ValueError, OSError):
            sig_ep = 0
        try:
            last_ep = float(last_f.read_text().strip()) if last_f.exists() else 0
        except (ValueError, OSError):
            last_ep = 0
        if sig_ep > 0:
            raw_cd = cad["cadence_active"] - int(now - sig_ep)
            next_s = max(0, raw_cd)
            if next_s == 0 and last_ep >= sig_ep:
                label = "delivered"
                debug += f" type=signal DELIVERED sig={sig_ep:.0f} last={last_ep:.0f}"
                return {"pulse_countdown": label, "next_seconds": 0, "_cd": debug}
            if next_s == 0 and last_ep < sig_ep:
                label = "pending"
                debug += f" type=signal PENDING sig={sig_ep:.0f} last={last_ep:.0f} age={int(now-sig_ep)}"
                return {"pulse_countdown": label, "next_seconds": 0, "_cd": debug}
            debug += f" type=signal sig={sig_ep:.0f} age={int(now-sig_ep)} cd_active={cad['cadence_active']}"
        else:
            if has_work and last_ep > 0 and (now - last_ep) < cad["cadence_active"] * 2:
                label = "delivered"
                debug += f" type=signal DELIVERED(nosig) last={last_ep:.0f}"
                return {"pulse_countdown": label, "next_seconds": 0, "_cd": debug}
            if has_work:
                debug += f" type=signal PENDING(nosig) last={last_ep:.0f} default={cad['cadence_active']}"
                return {"pulse_countdown": "pending", "next_seconds": 0, "_cd": debug}
            debug += f" type=signal sig=NONE no-countdown default={cad['cadence_active']}"
            return {"pulse_countdown": "signal-wait", "next_seconds": -1, "_cd": debug}

    # Arthur 2026-06-30「直接讀真正的 timer」: for the numeric-countdown path, prefer the governor's
    # OWN timer (governor.json cadence-elapsed, age-advanced) over this module's parallel re-derivation.
    # BUT only when there is NO actionable work: Arthur 2026-06-30 15:04「有 inbox 有 WPT 應該是倒數 60 秒,
    # 不論實情如何」. governor.json's `cadence` is the HEARTBEAT cadence (1800s); applying it to a seat that
    # HAS work overrode calc_countdown's correct cadence_active (60s) path above → the panel showed
    # finch 'WPT:16 Inbox:2 next:16m56s' instead of a ~60s directed-work countdown (Arthur's complaint).
    # So: has_work → keep the local cadence_active countdown (short, directed-work); !has_work → use the
    # governor's authoritative heartbeat timer. Fall back locally when governor.json missing/stale.
    if not has_work:
        gov = governor_next_seconds(name, now)
        if gov is not None:
            next_s = gov["next_seconds"]
            debug += f" governor-timer next={next_s} cad={gov['cadence']} elapsed={gov['elapsed']} json_age={gov['json_age']}"
    if next_s < 60:
        label = f"{next_s}s"
    else:
        label = f"{next_s // 60}m{next_s % 60}s"
    return {"pulse_countdown": label, "next_seconds": next_s, "_cd": debug}


def reconcile_countdown_with_delivery(delivery: str, computed: dict) -> dict:
    """Align the displayed pulse_countdown with the AUTHORITATIVE per-tick `delivery` decision
    from the WAG log.

    Finch 2026-05-31 (Arthur「WAG 在送但 Workbench 顯示對不上 要對齊」, WPT
    BH.WAG.WorkbenchDisplayAlign): calc_countdown() derives a countdown independently from
    wag-<name>.signal/.last state files, but wag.sh's actual delivery decision (seat-block,
    post-delivery cooldown, self-contained suppression, working-deferred …) is richer than that
    model. The two were computed side-by-side and could contradict (log says `blocked:per-seat`
    while the countdown kept ticking → Arthur reads it as "broken"). The WAG log `delivery` field
    IS what the governor actually did this tick, so it wins; calc_countdown stays only as the
    fallback when `delivery` carries no definitive verdict.
    """
    d = (delivery or "").strip()
    if not d or d in ("none",):
        return computed
    import re as _re
    out = dict(computed)
    # cooldown / countdown carry an authoritative "(elapsed/total)" → show the real remaining
    m = _re.match(r"blocked:(cooldown|countdown)\((\d+)s/(\d+)s\)", d)
    if m:
        elapsed, total = int(m.group(2)), int(m.group(3))
        rem = max(0, total - elapsed)
        out["pulse_countdown"] = f"{rem}s" if rem < 60 else f"{rem // 60}m{rem % 60}s"
        out["next_seconds"] = rem
        out["_cd"] = f"from-delivery:{d}"
        return out
    # definitive non-ticking states → a countdown would be misleading; show the reason
    label_map = {
        # Husk and WAG are independent controls; a per-seat WAG pause is not a seat state.
        "blocked:per-seat": "WAG-paused",
        "blocked:working": "working",
        "blocked:self-contained": "on-task",
        "working-deferred": "working",
        "blocked-by-toggle": "WAG-off",
        "wag-blocked": "WAG-off",
    }
    for prefix, label in label_map.items():
        if d.startswith(prefix):
            out["pulse_countdown"] = label
            out["next_seconds"] = -1
            out["_cd"] = f"from-delivery:{d}"
            return out
    # actual delivery this tick → KEEP the computed countdown (Finch.WAG.SensorReset1s root
    # cause, diag journal 65/65 entries = this branch): the governor's last log line stays the
    # delivery verdict until a LATER tick rewrites it, so pinning "delivered"/next=0 here held
    # the seat at ~0-1s for most of each pulse interval — Arthur read it as「一直刷回 1s」.
    # The Delivery column already shows the fired verdict; Next should keep ticking.
    if d in ("pane", "wpt-prompt", "inbox-prompt", "receipt-suppressed") or d.startswith("blocked-workset-prompt"):
        out["_cd"] = f"from-delivery:{d}(countdown-kept)"
        return out
    # unknown delivery token → keep computed (fail-safe)
    return out


def derive_wag_next_state(
    *,
    heartbeat_countdown: dict,
    directed_countdown: dict | None,
    delivery: str,
    cadence: dict,
    idle: bool,
    has_work: bool,
    execution_state: str,
) -> dict:
    """Return the four independent WAG.next truth axes for UI/API consumers.

    ``pulse_countdown`` is a legacy display projection.  It cannot safely carry
    schedule, delivery eligibility, runtime execution, and work demand at once:
    in particular, a WAG delivery pause used to overwrite a live heartbeat
    countdown with ``-1``.  Keep the axes separate and let a consumer choose its
    presentation without reconstructing precedence in JavaScript.
    """

    def _seconds(countdown: dict | None) -> int | None:
        if not isinstance(countdown, dict):
            return None
        value = countdown.get("next_seconds")
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)) and value >= 0:
            return int(value)
        return None

    d = (delivery or "").strip()
    if d.startswith(("blocked-by-toggle", "wag-blocked")):
        delivery_allowed, delivery_reason = False, "wag-off"
    elif d.startswith("blocked:per-seat"):
        delivery_allowed, delivery_reason = False, "seat-wag-paused"
    elif d.startswith("blocked:working") or d.startswith("working-deferred"):
        delivery_allowed, delivery_reason = True, "working-deferred"
    elif d.startswith("blocked:self-contained"):
        delivery_allowed, delivery_reason = True, "self-contained"
    else:
        delivery_allowed, delivery_reason = True, (d or "eligible")

    heartbeat_enabled = bool(cadence.get("heartbeat_capable")) and not bool(
        cadence.get("heartbeat_paused")
    )
    if heartbeat_enabled:
        heartbeat_reason = "counting" if idle else "awaiting-idle"
    elif cadence.get("heartbeat_capable"):
        heartbeat_reason = "heartbeat-paused"
    else:
        heartbeat_reason = "event-driven"

    return {
        "heartbeat_schedule": {
            "enabled": heartbeat_enabled,
            "cadence_seconds": int(cadence.get("cadence_idle") or 0),
            "next_seconds": _seconds(heartbeat_countdown) if heartbeat_enabled else None,
            "reason": heartbeat_reason,
        },
        "delivery_gate": {
            "allowed": delivery_allowed,
            "reason": delivery_reason,
        },
        "execution_state": execution_state or ("idle" if idle else "working"),
        "demand_state": {
            "kind": "actionable" if has_work else "none",
            "directed_next_seconds": _seconds(directed_countdown) if has_work else None,
        },
    }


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

    # Unknown/isolated is not a transition to working. Do not reset the
    # previous observed duration merely because a dashboard was opened.
    if agent["state"] in {"working", "idle"} and not agent["pane_missing"]:
        dur = track_duration(name, agent["idle"], now)
    else:
        dur = {"duration_sec": -1, "duration_label": "?"}
    agent["duration_sec"] = dur["duration_sec"]
    agent["duration_label"] = dur["duration_label"]

    # `wpt` is a display/backlog count in /api/seats/state. WAG countdown semantics
    # must use actionable work only; blocked/holding backlog must not create a fake
    # next-pulse countdown.
    try:
        wpt_signal = int(agent.get("wpt_actionable", agent.get("wpt", 0)) or 0)
    except (TypeError, ValueError):
        wpt_signal = 0
    has_work = wpt_signal > 0
    agent["countdown_has_work"] = has_work
    # Keep heartbeat timing and directed-work timing distinct.  The former is
    # still meaningful when WAG delivery is paused; the latter is only relevant
    # when actionable demand exists.
    heartbeat_cd = calc_countdown(name, False, agent["idle"], now)
    directed_cd = calc_countdown(name, True, agent["idle"], now) if has_work else None
    cd = directed_cd or heartbeat_cd
    # Align with the authoritative WAG-log delivery decision (BH.WAG.WorkbenchDisplayAlign):
    # the `delivery` field came straight off the governor tick and supersedes the independently
    # computed countdown when it carries a definitive verdict.
    cd = reconcile_countdown_with_delivery(agent.get("delivery", ""), cd)
    agent["pulse_countdown"] = cd["pulse_countdown"]
    # Expose the numeric next_seconds so the frontend can tick the countdown DOWN every second
    # client-side and only correct against the server on each poll — Arthur 2026-06-30「WAG.next.timer
    # 並沒有真正實時同步 導致我會焦慮」. Without a number the panel showed a STATIC string (e.g.
    # "18m32s") frozen between polls → looked stuck/desynced. -1 = no live countdown (working/stopped/
    # signal-wait/pending labels) → frontend shows the label as-is and does not tick.
    agent["next_seconds"] = cd.get("next_seconds", -1)
    agent["_cd"] = cd.get("_cd", "")
    agent["wag_next"] = derive_wag_next_state(
        heartbeat_countdown=heartbeat_cd,
        directed_countdown=directed_cd,
        delivery=agent.get("delivery", ""),
        cadence=_cadence_state,
        idle=agent["idle"],
        has_work=has_work,
        execution_state=agent["state"],
    )
    # Arthur 2026-06-30 15:04 (不滿意)「有 inbox 有 WPT 應該是倒數 60 秒 不論實情如何 你顯示給我是這樣
    # 那就是你的問題」: an IDLE seat that HAS actionable work (wpt>0 or inbox>0) MUST show a live ~60s
    # directed countdown, period. reconcile maps working-deferred→"working"(static) and stale bases
    # produced "0s"/heartbeat "16m56s" — all of which Arthur rejects for an idle+work seat. Override to a
    # deterministic cyclic cadence_active countdown (1..N, advances via the frontend client-tick, resets
    # each poll) so the panel always shows the seat "about to be pulsed". Non-idle (truly working) seats
    # keep their label — they are running, not waiting. has_work=False keeps the governor heartbeat timer.
    if has_work and agent.get("idle"):
        _ca = read_agent_cadence(name).get("cadence_active", 60) or 60
        if _ca <= 0:
            _ca = 60
        _base = 0.0
        for _bf in (STATE_DIR / f"wag-{name}.idle_entered_at", STATE_DIR / f"wag-{name}.last"):
            try:
                if _bf.exists():
                    _v = float(_bf.read_text().strip())
                    if _v > _base:
                        _base = _v
            except (ValueError, OSError):
                pass
        _elapsed = int(now - _base) if _base > 0 else 0
        _ns = _ca - (_elapsed % _ca)  # cyclic 1.._ca → never 0, never heartbeat-long
        agent["next_seconds"] = _ns
        agent["pulse_countdown"] = f"{_ns}s" if _ns < 60 else f"{_ns // 60}m{_ns % 60}s"
        agent["_cd"] = f"idle+work directed-countdown ca={_ca} base={_base:.0f} elapsed={_elapsed} (Arthur 15:04)"
        agent["wag_next"]["demand_state"]["directed_next_seconds"] = _ns

    # Husk availability is an independent agent-message surface.  It must not
    # rewrite the WAG countdown or imply that the seat is disabled; WAG delivery
    # is gated only by wag-block.json in the delivery motor.
    if agent.get("husk_on") is False:
        agent["_cd"] = (agent.get("_cd", "") + ";husk=off-independent").lstrip(";")
    # Finch.WAG.SensorReset1s diagnostic (Arthur 2026-06-12 04:07「Aster 的 WAG.sensor 會一直刷回
    # 1s」; not reproducible from idle state): whenever a suspicious sub-3s countdown is computed,
    # journal the full inputs so the NEXT live occurrence pins the producing branch. Cheap append,
    # fail-open. Remove after root-cause (tag: wag-sensor-1s-diag).
    try:
        _ns = cd.get("next_seconds", -1)
        if isinstance(_ns, (int, float)) and 0 <= _ns <= 3:
            _diag = {"ts": int(now), "agent": name, "next_seconds": _ns,
                     "pulse_countdown": cd.get("pulse_countdown"), "cd_branch": cd.get("_cd", ""),
                     "delivery": agent.get("delivery", ""), "idle": agent.get("idle"),
                     "wpt": agent.get("wpt")}
            with open(str(WORK_ROOT / ".bh" / "sentinel-log" / "wag-sensor-1s-diag.jsonl"), "a",
                      encoding="utf-8") as _f:
                _f.write(json.dumps(_diag, ensure_ascii=False) + "\n")
    except Exception:
        pass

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

    if "model" not in agent:  # p1207-g6: node-a husk observation when the slots file has no entry
        try:
            husk = bh_body.body_module("husk_observed").load(name, WORK_ROOT)
            agent["model"] = husk.get("model", "UNKNOWN")
            agent.setdefault("runtime", husk.get("runtime", "UNKNOWN"))
            agent["husk_observation"] = husk
        except (OSError, ValueError, KeyError, ImportError):
            agent["model"] = "UNKNOWN"

    return agent
