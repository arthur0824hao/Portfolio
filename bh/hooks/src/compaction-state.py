#!/usr/bin/env python3
"""compaction-state.py — make context compaction a VISIBLE seat state.

Arthur 2026-08-18T23:12:05 逐字：「然後compacting時wb這邊要有對應的state」.

WHY THIS EXISTS
---------------
Measured 2026-08-19 before writing a line: `grep -rni compact` over
`.bh/Workbench/website/backend/agent_state.py` returns **0** hits for a seat
state.  While a Claude Code seat is compacting, `detect_pane_state()` can only
reach one of two verdicts, and BOTH of them are wrong in the same way:

  * the pane still carries `esc to interrupt` / a token counter  -> "working"
  * the pane carries neither                                     -> "unknown/no-match"

So on the Workbench a compacting seat is indistinguishable from a seat that is
grinding on a task, or from a seat whose pane cannot be read at all.  That is
the same defect class this tree keeps hitting: **two opposite causes producing
the same number.**  Pane-scraping cannot fix it either, because the compaction
chrome is a transient render, not a durable fact.

THE FIX IS A PRODUCER, NOT A BETTER SCRAPER
-------------------------------------------
Claude Code fires `PreCompact` / `SessionStart source="compact"`; pi fires
`session_before_compact` / `session_compact` (or `session_compact_failed`).
Both pairs are authoritative runtime lifecycle edges, not screen inference.
The pi BH companion extension translates its native pair to this recorder's
stable two-edge payload and sets `runtime=pi`.

  PreCompact                 -> phase=compacting   (start edge)
  SessionStart source=compact-> phase=resumed      (terminal edge, + duration)

Every other event is ignored (exit 0, no write): a SessionStart with
source=startup/resume/clear is not a compaction and must never look like one.

WHAT THIS DELIBERATELY DOES NOT DO
----------------------------------
* It does not invent a sixth lifecycle enum.  The WAG runtime adapter consumes
  this axis by temporarily overlaying a live compaction as ordinary `working`,
  preserving the existing delivery vocabulary while preventing false-idle.
* It never blocks.  A hook that can fail a compaction is worse than no hook.
* It does not guess the seat.  `pane-resolve.sh` answers `unknown` for a bogus
  pane (verified as a negative control, 2026-08-19), so an `unknown` here is a
  real "I could not tell", and it is written down as such rather than being
  silently attributed to a plausible default seat.  A confident, reasonable,
  WRONG identity is worse than no identity (2026-08-18, the statusline that
  called itself kestrel-1 from every seat).
* On the end edge it does not invent a start time.  If no start edge was ever
  observed, `started_at` stays null and `resume_without_observed_start` is set —
  that flag IS the signal that the PreCompact leg is broken on that host.

READBACK
--------
    bh .bh/hooks/compaction-state.py --read <seat>       # one seat, JSON
    bh .bh/hooks/compaction-state.py --read-all          # every seat, JSON
    bh .bh/hooks/compaction-state.py --self-test         # hermetic, no live state

Store: $WORK_ROOT/.bh/sentinel-state/compaction/<seat>.json  (schema v1)
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SCHEMA = "bh.compaction-state/v1"

# A compaction that started and was never observed to finish must not read as
# "compacting" forever — an indefinitely stuck badge is exactly the false
# certainty this hook exists to remove.  Past the TTL the state becomes
# `compacting-stale`, which is a THIRD verdict, not a silent fallback to normal.
DEFAULT_TTL_SEC = 900


def work_root() -> Path:
    return Path(os.environ.get("WORK_ROOT") or "<WORK_ROOT>")


def store_dir(root: Path | None = None) -> Path:
    root = root or work_root()
    return root / ".bh" / "sentinel-state" / "compaction"


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(epoch))


def resolve_seat(root: Path) -> tuple[str, str]:
    """Return (seat, how_we_know).  Never fabricates: falls back to 'unknown'."""
    for env_name in ("BH_SEAT", "INBOX_FROM", "BH_AGENT"):
        value = (os.environ.get(env_name) or "").strip()
        if value:
            return value.lower(), f"env:{env_name}"
    resolver = root / ".bh" / "scripts" / "sensors" / "pane-resolve.sh"
    if resolver.exists():
        try:
            proc = subprocess.run(
                ["bash", str(resolver), "--role", os.environ.get("TMUX_PANE", "")],
                text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                timeout=8, check=False,
            )
            seat = (proc.stdout or "").strip().lower()
            # The resolver's own miss token. Passing it through as if it were a
            # seat name would create a phantom seat file called "unknown".
            if seat and seat != "unknown":
                return seat, "pane-resolve"
            if seat == "unknown":
                return "unknown", "pane-resolve:miss"
        except Exception:
            return "unknown", "pane-resolve:error"
    return "unknown", "unresolved"


def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_raw(seat: str, root: Path | None = None) -> dict | None:
    path = store_dir(root) / f"{seat}.json"
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def record(event: str, source: str, hook_input: dict, root: Path | None = None) -> dict | None:
    """Write the start or end edge. Returns the record, or None if not a compaction."""
    root = root or work_root()
    now = time.time()

    if event == "PreCompact":
        phase = "compacting"
    elif event == "SessionStart" and source == "compact":
        phase = "resumed"
    else:
        return None

    seat, seat_source = resolve_seat(root)
    prior = _read_raw(seat, root) or {}

    rec = {
        "schema": SCHEMA,
        "seat": seat,
        "seat_source": seat_source,
        "phase": phase,
        "host": socket.gethostname(),
        "pid": os.getppid(),
        "session_id": str(hook_input.get("session_id") or ""),
        "runtime": str(hook_input.get("runtime") or "claude-code"),
        "native_event": str(hook_input.get("pi_event_name") or event),
        "outcome": str(hook_input.get("compaction_outcome") or ("started" if phase == "compacting" else "completed")),
        "written_at": int(now),
        "written_iso": _iso(now),
    }

    if phase == "compacting":
        rec["trigger"] = str(hook_input.get("trigger") or "")
        rec["started_at"] = int(now)
        rec["started_iso"] = _iso(now)
        rec["ended_at"] = None
        rec["ended_iso"] = None
        rec["duration_sec"] = None
        # Carry the previous completed compaction forward so "how long since the
        # last one" survives the next start edge.
        rec["prev_ended_at"] = prior.get("ended_at")
        rec["compaction_count"] = int(prior.get("compaction_count") or 0) + 1
    else:
        started = prior.get("started_at")
        # Only pair the end edge with a start from the SAME session. A start
        # left behind by a different session is not evidence about this one.
        same_session = (
            bool(started)
            and str(prior.get("session_id") or "") == rec["session_id"]
            and str(prior.get("phase") or "") == "compacting"
        )
        rec["trigger"] = str(prior.get("trigger") or "") if same_session else ""
        rec["started_at"] = int(started) if same_session else None
        rec["started_iso"] = prior.get("started_iso") if same_session else None
        rec["ended_at"] = int(now)
        rec["ended_iso"] = _iso(now)
        rec["duration_sec"] = int(now - started) if same_session else None
        # ★ The load-bearing diagnostic: a resume with no matching start means the
        # PreCompact leg never fired here. Without this flag that failure is
        # invisible — the seat would just look like it compacted instantly.
        rec["resume_without_observed_start"] = not same_session
        rec["compaction_count"] = int(prior.get("compaction_count") or 0)

    _atomic_write(store_dir(root) / f"{seat}.json", rec)
    return rec


def read_state(seat: str, root: Path | None = None, now: float = 0.0, ttl: int = 0) -> dict:
    """Classify a seat's compaction state. Four verdicts, all distinguishable."""
    root = root or work_root()
    now = now or time.time()
    ttl = ttl or int(os.environ.get("BH_COMPACTION_TTL_SEC") or DEFAULT_TTL_SEC)
    raw = _read_raw(seat, root)

    if raw is None:
        # ★ NOT "not compacting". We have never seen this seat compact, and that
        # covers two different worlds: it genuinely has not, or its runtime's
        # lifecycle producer is absent/broken.  Collapsing those into "no"
        # would assert something we cannot observe.
        return {"seat": seat, "compacting": False, "verdict": "never-observed",
                "label": "—", "age_sec": None, "detail": "no compaction record for this seat"}

    phase = str(raw.get("phase") or "")
    if phase == "compacting":
        started = int(raw.get("started_at") or 0)
        age = int(now - started) if started else None
        if age is not None and age <= ttl:
            return {"seat": seat, "compacting": True, "verdict": "compacting",
                    "label": f"compacting {age}s", "age_sec": age,
                    "trigger": raw.get("trigger") or "", "session_id": raw.get("session_id") or "",
                    "runtime": raw.get("runtime") or "unknown",
                    "detail": "compaction start edge fired and no terminal edge seen yet"}
        return {"seat": seat, "compacting": False, "verdict": "compacting-stale",
                "label": "compact? stale", "age_sec": age,
                "trigger": raw.get("trigger") or "", "session_id": raw.get("session_id") or "",
                "detail": f"compaction started {age}s ago (>{ttl}s) and was never observed to finish"}

    if phase == "resumed":
        ended = int(raw.get("ended_at") or 0)
        since = int(now - ended) if ended else None
        dur = raw.get("duration_sec")
        detail = f"compaction terminal edge observed ({raw.get('outcome') or 'completed'})"
        if raw.get("resume_without_observed_start"):
            detail += " (★ no matching PreCompact edge — start leg not firing on that host)"
        return {"seat": seat, "compacting": False, "verdict": "not-compacting",
                "label": f"last compact {since}s ago" if since is not None else "last compact ?",
                "age_sec": since, "last_duration_sec": dur,
                "compaction_count": raw.get("compaction_count"),
                "resume_without_observed_start": bool(raw.get("resume_without_observed_start")),
                "session_id": raw.get("session_id") or "", "detail": detail}

    return {"seat": seat, "compacting": False, "verdict": "unreadable",
            "label": "compact?", "age_sec": None,
            "detail": f"record present but phase={phase!r} is not a known edge"}


def read_all(root: Path | None = None, now: float = 0.0, ttl: int = 0) -> dict:
    root = root or work_root()
    directory = store_dir(root)
    seats = sorted(p.stem for p in directory.glob("*.json")) if directory.exists() else []
    return {
        "schema": SCHEMA,
        "store": str(directory),
        "seats_with_records": len(seats),
        "compacting_now": sum(1 for s in seats if read_state(s, root, now, ttl)["compacting"]),
        "states": {s: read_state(s, root, now, ttl) for s in seats},
    }


# ── self-test ───────────────────────────────────────────────────────────────
def self_test() -> int:
    import shutil
    checks: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        checks.append((name, bool(cond), detail))

    tmp = Path(tempfile.mkdtemp(prefix="compaction-state-selftest-"))
    root = tmp / "Work"
    (root / ".bh" / "sentinel-state").mkdir(parents=True, exist_ok=True)
    env_backup = {k: os.environ.get(k) for k in ("BH_SEAT", "INBOX_FROM", "BH_AGENT")}
    os.environ["BH_SEAT"] = "selftest-seat"
    try:
        # 1. events that are NOT compaction must write nothing at all.
        for ev, src in (("SessionStart", "startup"), ("SessionStart", "resume"),
                        ("SessionStart", "clear"), ("Stop", ""), ("PreToolUse", "")):
            check(f"ignores.{ev}:{src or 'none'}",
                  record(ev, src, {"session_id": "s1"}, root) is None,
                  "a non-compaction event must not create a compaction record")
        check("ignores.leave-no-file", not (store_dir(root) / "selftest-seat.json").exists(),
              "no store file may exist after only non-compaction events")

        # 2. no file at all => never-observed, and NOT a confident "not compacting".
        st = read_state("selftest-seat", root)
        check("empty.verdict-never-observed", st["verdict"] == "never-observed", str(st))
        check("empty.not-compacting", st["compacting"] is False, str(st))

        # 3. start edge.
        rec = record("PreCompact", "", {"session_id": "s1", "trigger": "manual"}, root)
        check("start.record-written", rec is not None and rec["phase"] == "compacting", str(rec))
        check("start.trigger-kept", rec and rec.get("trigger") == "manual", str(rec))
        check("start.count-1", rec and rec.get("compaction_count") == 1, str(rec))
        st = read_state("selftest-seat", root)
        check("start.verdict-compacting", st["verdict"] == "compacting", str(st))
        check("start.compacting-true", st["compacting"] is True, str(st))

        # 4. ★ NEGATIVE CONTROL for the TTL: the same record, read far enough in the
        #    future, must stop claiming "compacting". A badge that can never turn
        #    off is the failure mode this whole file is trying to prevent, and a
        #    test that only ever reads at t=now would never catch it.
        st_future = read_state("selftest-seat", root, now=time.time() + DEFAULT_TTL_SEC + 60)
        check("ttl.goes-stale", st_future["verdict"] == "compacting-stale", str(st_future))
        check("ttl.stale-is-not-compacting", st_future["compacting"] is False, str(st_future))
        check("ttl.stale-is-not-never-observed", st_future["verdict"] != "never-observed",
              "stale must stay distinguishable from 'we never saw it'")

        # 5. end edge, same session => paired, duration present.
        rec = record("SessionStart", "compact", {"session_id": "s1"}, root)
        check("end.record-written", rec is not None and rec["phase"] == "resumed", str(rec))
        check("end.paired-start", rec and rec.get("started_at") is not None, str(rec))
        check("end.duration-present", rec and rec.get("duration_sec") is not None, str(rec))
        check("end.no-orphan-flag", rec and rec.get("resume_without_observed_start") is False, str(rec))
        st = read_state("selftest-seat", root)
        check("end.verdict-not-compacting", st["verdict"] == "not-compacting", str(st))
        check("end.count-preserved", st.get("compaction_count") == 1, str(st))

        # 6. ★ orphan end edge (resume with no start, or a start from another
        #    session) must be FLAGGED, not silently paired. This is the check that
        #    tells us the PreCompact leg is dead on some host.
        rec = record("SessionStart", "compact", {"session_id": "OTHER-SESSION"}, root)
        check("orphan.flagged", rec and rec.get("resume_without_observed_start") is True, str(rec))
        check("orphan.no-invented-start", rec and rec.get("started_at") is None,
              "a duration must never be invented from another session's start")
        check("orphan.no-invented-duration", rec and rec.get("duration_sec") is None, str(rec))

        # 7. cross-session start must not be paired either (same assertion, start side).
        record("PreCompact", "", {"session_id": "sA", "trigger": "auto"}, root)
        rec = record("SessionStart", "compact", {"session_id": "sB"}, root)
        check("cross-session.not-paired", rec and rec.get("started_at") is None, str(rec))

        # 8. read_all aggregates and counts only LIVE compactions.
        record("PreCompact", "", {"session_id": "s2"}, root)
        allst = read_all(root)
        check("readall.sees-seat", allst["seats_with_records"] == 1, str(allst["seats_with_records"]))
        check("readall.counts-live", allst["compacting_now"] == 1, str(allst["compacting_now"]))
        allst_future = read_all(root, now=time.time() + DEFAULT_TTL_SEC + 60)
        check("readall.stale-not-counted", allst_future["compacting_now"] == 0,
              str(allst_future["compacting_now"]))

        # 9. seat resolution must not fabricate. With every env hint removed and no
        #    resolver on this fixture root, the answer is 'unknown', not a guess.
        for key in ("BH_SEAT", "INBOX_FROM", "BH_AGENT"):
            os.environ.pop(key, None)
        seat, how = resolve_seat(root)
        check("seat.no-fabrication", seat == "unknown", f"seat={seat} how={how}")
        check("seat.names-its-source", how in {"unresolved", "pane-resolve:miss", "pane-resolve:error"},
              f"how={how}")
    finally:
        for key, value in env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(tmp, ignore_errors=True)

    failed = [c for c in checks if not c[1]]
    for name, ok, detail in checks:
        print(f"  {'PASS' if ok else 'FAIL'} {name}" + (f"  — {detail}" if not ok else ""))
    print(f"compaction-state self-test: {len(checks) - len(failed)}/{len(checks)}")
    return 1 if failed else 0


def main() -> int:
    argv = sys.argv[1:]

    if argv and argv[0] == "--self-test":
        return self_test()

    if argv and argv[0] == "--read":
        seat = argv[1] if len(argv) > 1 else resolve_seat(work_root())[0]
        print(json.dumps(read_state(seat), ensure_ascii=False, indent=2))
        return 0

    if argv and argv[0] == "--read-all":
        print(json.dumps(read_all(), ensure_ascii=False, indent=2))
        return 0

    # Hook mode. Contract: NEVER block, NEVER print to stdout (stdout on
    # SessionStart is injected into the seat's context — this hook has nothing
    # to say to the agent, only to the Workbench).
    try:
        raw = sys.stdin.read()
    except Exception:
        return 0
    try:
        hook_input = json.loads(raw) if raw.strip() else {}
    except Exception:
        hook_input = {}
    if not isinstance(hook_input, dict):
        hook_input = {}

    event = str(hook_input.get("hook_event_name") or "")
    source = str(hook_input.get("source") or "")
    # Allow an explicit override for wiring tests and for runtimes whose payload
    # shape differs; the env only names the event, it cannot fabricate a seat.
    event = os.environ.get("BH_COMPACTION_EVENT") or event
    source = os.environ.get("BH_COMPACTION_SOURCE") or source

    try:
        record(event, source, hook_input)
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        sys.exit(0)
