#!/usr/bin/env python3
"""BH-CNS Cron Dispatcher — reads registry/cron/state.yaml, dispatches due jobs."""
import fcntl, json, os, sys, time, subprocess, shlex, yaml
from pathlib import Path
from datetime import datetime, timezone

WORK_ROOT = Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3]))
REGISTRY = WORK_ROOT / "Project/plugins/bh-cns/skills/skill-system-bh-cns/registry/cron/state.yaml"
STATE_DIR = WORK_ROOT / ".bh/sentinel-state/cron-dispatch"
LOG_DIR = WORK_ROOT / ".bh/sentinel-log"
STATUS_DIR = LOG_DIR / "cron"  # per-job <name>.status.yaml liveness surface (sk-crontab parity,
# P-Finch-245 follow-up): centralization moved jobs off sk-crontab onto this dispatcher, but watchdog/
# immune liveness checks read <name>.status.yaml (last_run+exit_code). Writing only .last broke them
# (e.g. wpmq-watchdog false-fired "consumer NOT alive" → auto-disabled WPMQ while consumer was alive).

STATE_DIR.mkdir(parents=True, exist_ok=True)
STATUS_DIR.mkdir(parents=True, exist_ok=True)

LOCK_PATH = STATE_DIR / "dispatcher.lock"


def acquire_dispatch_lock(lock_path=LOCK_PATH):
    """Non-blocking mutual-exclusion guard around a full dispatch_once() pass (Finch 2026-07-26,
    live incident: BH.cron.immune-test-root.log showed two 'start' markers one minute apart with
    only ONE 'finish' between them, both resulting runs YELLOW/failed=1 -- root cause traced to
    this dispatcher having NO process-level lock at all).

    `bh-cns-keepalive.sh once` (this script's sole caller) fires from a `* * * * *` system-crontab
    entry -- every minute, unconditionally. dispatch_once() iterates the ENTIRE registry
    sequentially, running each due job to completion (or its own timeout) before moving to the
    next. At the top of an hour, many hourly-cadence jobs become due simultaneously; if their
    combined runtime this pass exceeds ~60s, the NEXT minute's crontab tick starts a SECOND
    dispatch_once() while the first is still mid-loop. mark_fire(name) only happens AFTER a job's
    subprocess.run() returns (line ~275) -- a classic TOCTOU window: both dispatcher processes can
    independently see the same job as "due" and fire it twice, concurrently, racing on the same
    log file / test execution.

    fcntl.flock(LOCK_EX | LOCK_NB) on a dedicated lockfile: the SECOND concurrent invocation fails
    to acquire and returns None immediately (no blocking wait -- a blocked-then-eventually-runs
    dispatcher would just shift the race, not fix it). The caller should skip that whole minute's
    dispatch pass and let the next crontab tick retry, which is the dispatcher's existing intended
    retry cadence anyway -- this changes nothing about WHEN jobs run, only prevents the SAME job
    from running twice in overlapping processes.
    """
    lock_file = open(lock_path, "a+")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock_file.close()
        return None
    return lock_file


def release_dispatch_lock(lock_file):
    if lock_file is None:
        return
    try:
        fcntl.flock(lock_file, fcntl.LOCK_UN)
    finally:
        lock_file.close()


def load_registry():
    if not REGISTRY.exists():
        return []
    data = yaml.safe_load(REGISTRY.read_text())
    return [e for e in (data.get("entries") or []) if e.get("status") == "active"]


def parse_cadence(cadence_str):
    """Parse cron-style cadence to seconds (simplified: */N or N units)."""
    s = str(cadence_str).strip()
    if s.startswith("*/"):
        try:
            return int(s[2:].split()[0]) * 60
        except ValueError:
            return 3600
    parts = s.split()
    if len(parts) == 5:
        minute = parts[0]
        if minute.startswith("*/"):
            return int(minute[2:]) * 60
        if minute == "*":
            return 60
        if minute == "0":
            return 3600
        try:
            return int(minute) * 60
        except ValueError:
            return 3600
    return 3600


def _cron_field_match(spec, val, is_dow=False):
    """Match ONE cron field against an int value. Supports '*', '*/N', 'A-B', 'A,B,C', single int.
    is_dow: cron day-of-week where 0 and 7 both mean Sunday."""
    spec = str(spec)
    if spec == "*":
        return True
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if part.startswith("*/"):
            try:
                step = int(part[2:])
                if step > 0 and val % step == 0:
                    return True
            except ValueError:
                pass
        elif "-" in part:
            try:
                lo, hi = (int(x) for x in part.split("-", 1))
                if lo <= val <= hi:
                    return True
            except ValueError:
                pass
        else:
            try:
                pv = int(part)
                if is_dow and pv == 7:
                    pv = 0
                if val == pv:
                    return True
            except ValueError:
                pass
    return False


def _matches_cron(parts, t):
    """parts = [minute, hour, dom, mon, dow]; t = time.struct_time (UTC)."""
    # Python tm_wday: Mon=0..Sun=6; cron dow: Sun=0..Sat=6 → convert.
    cron_wday = (t.tm_wday + 1) % 7
    return (_cron_field_match(parts[0], t.tm_min)
            and _cron_field_match(parts[1], t.tm_hour)
            and _cron_field_match(parts[2], t.tm_mday)
            and _cron_field_match(parts[3], t.tm_mon)
            and _cron_field_match(parts[4], cron_wday, is_dow=True))


def cron_due(cadence_str, now_ts, last_ts, lookback_days=8):
    """Real cron cadence with CATCH-UP semantics (fixes parse_cadence treating '0 4 * * *' as hourly,
    memory 21493). Fire iff the most-recent scheduled instant <= now is newer than last_fire.

    Why this shape (not interval, not naive same-minute match):
      - EXACT: a daily '0 4 * * *' fires at its 04:00 minute, NOT once an hour. A weekly '5 2 * * 0'
        fires Sunday 02:05. The old `elapsed >= parse_cadence` conflated minute-field with frequency.
      - ROBUST to missed dispatcher ticks: the dispatcher itself was dead 8 days (memory 21485). A
        naive "does now match the cron minute?" would MISS the slot if the tick that minute is skipped.
        Catch-up = compare last_fire to the latest scheduled instant <= now, so a revived dispatcher
        fires each overdue job exactly ONCE (no per-missed-slot thundering herd, no missed slot).
      - All times UTC: the registry documents cadences in UTC (e.g. pg-backup '0 4 * * *' = 04:00 UTC).

    Falls back to the legacy interval (parse_cadence) for malformed / non-5-field specs."""
    parts = str(cadence_str).split()
    if len(parts) != 5:
        return (now_ts - last_ts) >= parse_cadence(cadence_str)
    base = int(now_ts) - (int(now_ts) % 60)  # align to current minute boundary (UTC)
    for i in range(lookback_days * 24 * 60 + 1):
        cand = base - i * 60
        if _matches_cron(parts, time.gmtime(cand)):
            return last_ts < cand  # fire iff we have not already fired at/after this scheduled minute
    return False  # no scheduled instant within lookback window → not due


def last_fire(name):
    f = STATE_DIR / f"{name}.last"
    if f.exists():
        try:
            return float(f.read_text().strip())
        except ValueError:
            return 0
    return 0


def mark_fire(name):
    (STATE_DIR / f"{name}.last").write_text(str(time.time()))


def _utc_now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_log_marker(handle, marker):
    handle.write(json.dumps(marker, ensure_ascii=True) + "\n")
    handle.flush()


def _job_log_path(name):
    return STATUS_DIR / f"{name}.log"


def write_status(name, exit_code, ts, log_path=None):
    """Write the per-job liveness surface watchdog/immune checks read (sk-crontab parity).
    last_run + exit_code let _consumer_alive()-style gates confirm a clean recent run."""
    log_path = log_path or _job_log_path(name)
    (STATUS_DIR / f"{name}.status.yaml").write_text(
        f"job: {name}\nlast_run: '{ts}'\nexit_code: {exit_code}\nlog_path: {log_path}\n"
    )


def dispatch_once():
    entries = load_registry()
    now = time.time()
    ts = _utc_now_iso()
    dispatched = 0

    # P0 self-alarm (2026-06-02 incident): a populated registry NEVER legitimately yields 0 active
    # entries. When the registry file was clobbered to an old 7-entry/no-status version, load_registry()
    # returned 0 → the dispatcher silently dispatched nothing → ALL ~49 crons went dark for ~47min,
    # including every watchdog (immune-test-root / agent-liveness / wpmq-watchdog / bare-nerve) — which
    # are THEMSELVES registry crons, so none could alarm. This dispatcher (driven by the system-crontab
    # keepalive) records the alarm each run. No anonymous inbox/page or delivery stamp is allowed.
    if not entries:
        alarm = LOG_DIR / "cron-dispatch.log"
        try:
            with open(alarm, "a") as f:
                f.write(f"[{ts}] P0 REGISTRY-EMPTY load_registry()=0 active — ALL crons dark. "
                        f"registry={REGISTRY} (clobbered?). Inspect the registry and restore the intended rows.\n")
        except Exception:
            pass
        print(
            f"BLOCKED Agent Thread: P0 registry-empty alarm registry={REGISTRY}; "
            "dispatcher has no issued WPT or registered Agent sender; alarm retained in cron-dispatch.log",
            file=sys.stderr,
        )
        return 0

    # Registry healthy (non-empty) → self-clear any stale registry-empty alarm + antigen (Finch 2026-06-03:
    # antigen-GC-gap fix — detectors should clear their own antigen when the condition resolves, like
    # workbench-write-enable-sensor. Was: cron-dark antigen persisted after recovery → false-critical noise).
    try:
        (STATE_DIR / "registry-empty-alarm.ts").unlink(missing_ok=True)
        (WORK_ROOT / ".bh/sentinel-state/antigen/nerve-cron-dispatcher-dark-registry-empty.antigen").unlink(missing_ok=True)
    except Exception:
        pass

    for entry in entries:
        name = entry.get("name", "")
        script = str(entry.get("source_path", "")).replace("$WORK", str(WORK_ROOT))

        # Real cron cadence (catch-up, UTC) — replaced the parse_cadence interval that treated
        # any 'M H * * *' as hourly (memory 21493: '0 4 * * *' -> 3600). See cron_due() docstring.
        if not cron_due(entry.get("cadence", "0 * * * *"), now, last_fire(name)):
            continue

        if not Path(script).exists():
            continue

        # W17 Q1=A freeze-exit gate (Woodpecker-17, Arthur A): every cron MUST pass the dispatch-gate
        # (allowlist read-only/observability vs mutation-gated + anti-storm guard) BEFORE firing. Gated /
        # not-allowlisted crons stay frozen; a forming storm (P-Aster-315) SKIPs even an allowed cron. This
        # is what makes re-enabling the dispatcher SAFE post-freeze. fail-CLOSED: gate error → SKIP.
        try:
            _gate = subprocess.run(
                [sys.executable, str(WORK_ROOT / ".bh/scripts/cron-dispatch-gate.py"),
                 name, "--source-path", str(entry.get("source_path", ""))],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
            if _gate.returncode != 0:
                continue  # SKIP: gated / not-allowlisted / storm-forming (the gate logs the reason)
        except Exception:
            continue  # gate unavailable/timeout → fail-CLOSED SKIP (freeze caution)

        # Build argv: pick interpreter by extension (.py → python3, else bash) and append the entry's
        # declared args. The old code ran every cron as `bash <script>` with NO args, so .py crons
        # (bash can't interpret them) and arg/subcommand crons errored rc=2 on every fire. Fixed
        # 2026-05-29 (Lark-28 follow-on) alongside the state.yaml syntax repair that had stalled ALL
        # dispatch since 05-21. Safe for existing .sh-no-args crons: cmd is byte-identical for them.
        raw_args = entry.get("source_args", entry.get("args", "")) or ""
        try:
            arg_list = shlex.split(str(raw_args)) if raw_args else []
        except ValueError:
            arg_list = str(raw_args).split()
        interp = [sys.executable] if script.endswith(".py") else ["bash"]
        cmd = interp + [script] + arg_list
        log_path = _job_log_path(name)
        # Per-job timeout override (Finch.MechanismConsolidation motor-wiring 2026-07-03): the fixed 60s
        # killed heavy nightly jobs (memory-dream `cycle --apply` over ~15k memories -> TIMEOUT 124, audit
        # ledger D4). A job may declare `timeout_sec:` in the cron registry; light jobs keep the 60s default.
        try:
            job_timeout = max(1, int(entry.get("timeout_sec", 60) or 60))
        except (TypeError, ValueError):
            job_timeout = 60

        try:
            start_ts = _utc_now_iso()
            with log_path.open("a", encoding="utf-8") as handle:
                _write_log_marker(handle, {"event": "start", "job": name, "timestamp": start_ts})
                result = subprocess.run(
                    cmd,
                    cwd=str(WORK_ROOT),
                    text=True,
                    stdout=handle,
                    stderr=handle,
                    timeout=job_timeout,
                    check=False,
                )
                finish_ts = _utc_now_iso()
                _write_log_marker(
                    handle,
                    {"event": "finish", "job": name, "timestamp": finish_ts, "exit_code": int(result.returncode)},
                )
            mark_fire(name)
            write_status(name, result.returncode, finish_ts, log_path)
            dispatched += 1
            if result.returncode != 0:
                # ★READ-MODIFY-WRITE ON A FILE THREE BRANCHES APPEND TO (fixed 2026-07-14).
                #
                # This was `log.write_text(log.read_text() + line)`: slurp 72KB, concatenate, rewrite the whole
                # file. The TIMEOUT and ERROR branches two blocks below both use `open(log, "a")` — an atomic
                # append. So the same log had two writers doing it right and one doing it wrong.
                #
                # The dispatcher fires many jobs; when two failed close enough together, the second one's
                # read_text() happened before the first one's write_text() landed, and the first WARN was
                # silently overwritten. A LOG THAT DROPS ENTRIES UNDER LOAD DROPS THEM EXACTLY WHEN THINGS ARE
                # GOING WRONG — the one moment it exists for.
                with open(LOG_DIR / "cron-dispatch.log", "a", encoding="utf-8") as f:
                    f.write(f"[{ts}] WARN {name} rc={result.returncode}\n")
        except subprocess.TimeoutExpired:
            finish_ts = _utc_now_iso()
            with log_path.open("a", encoding="utf-8") as handle:
                _write_log_marker(handle, {"event": "timeout", "job": name, "timestamp": finish_ts, "exit_code": 124})
            mark_fire(name)
            write_status(name, 124, finish_ts, log_path)  # 124 = timeout (not a clean run → liveness gates see not-alive)
            log = LOG_DIR / "cron-dispatch.log"
            with open(log, "a") as f:
                f.write(f"[{ts}] TIMEOUT {name}\n")
        except Exception as e:
            finish_ts = _utc_now_iso()
            with log_path.open("a", encoding="utf-8") as handle:
                _write_log_marker(handle, {"event": "error", "job": name, "timestamp": finish_ts, "exit_code": 1, "error": str(e)})
            write_status(name, 1, finish_ts, log_path)  # dispatch-layer failure → non-zero so liveness gates see not-alive
            with open(LOG_DIR / "cron-dispatch.log", "a") as f:
                f.write(f"[{ts}] ERROR {name}: {e}\n")

    return dispatched


def self_test():
    """PAT for cron_due — hourly / daily / step-minute / step-hour / weekly / catch-up + the exact
    bug Aster cited (memory 21493: '0 4 * * *' and '0 0 * * *' must NOT fire hourly)."""
    import calendar

    def U(Y, M, D, h, m):
        return calendar.timegm((Y, M, D, h, m, 0, 0, 0, 0))

    cases = [
        # (label, cadence, now, last_fire, expected_due)
        ("hourly new-hour",                 "0 * * * *",   U(2026, 5, 30, 13, 0),  U(2026, 5, 30, 12, 0), True),
        ("hourly same-hour (no double)",    "0 * * * *",   U(2026, 5, 30, 13, 30), U(2026, 5, 30, 13, 0), False),
        ("daily at-slot",                   "0 4 * * *",   U(2026, 5, 30, 4, 0),   U(2026, 5, 29, 4, 0),  True),
        ("daily after-slot (was-hourly BUG)", "0 4 * * *", U(2026, 5, 30, 5, 0),   U(2026, 5, 30, 4, 0),  False),
        ("daily before-slot",               "0 4 * * *",   U(2026, 5, 30, 3, 59),  U(2026, 5, 29, 4, 0),  False),
        ("daily catch-up (missed ticks)",   "0 4 * * *",   U(2026, 5, 30, 6, 0),   U(2026, 5, 28, 4, 0),  True),
        ("step-minute hit",                 "*/5 * * * *", U(2026, 5, 30, 13, 5),  U(2026, 5, 30, 13, 0), True),
        ("step-minute same-slot",           "*/5 * * * *", U(2026, 5, 30, 13, 6),  U(2026, 5, 30, 13, 5), False),
        ("step-hour hit",                   "0 */6 * * *", U(2026, 5, 30, 6, 0),   U(2026, 5, 30, 0, 0),  True),
        ("step-hour after",                 "0 */6 * * *", U(2026, 5, 30, 7, 0),   U(2026, 5, 30, 6, 0),  False),
        ("every-minute",                    "* * * * *",   U(2026, 5, 30, 13, 7),  U(2026, 5, 30, 13, 6), True),
        ("midnight NOT hourly (memory21493)", "0 0 * * *", U(2026, 5, 30, 13, 0),  U(2026, 5, 30, 0, 5),  False),
    ]
    # weekly: locate a real Sunday 02:05 UTC in late May 2026 (no hardcoded weekday assumption)
    sun = next(U(2026, 5, d, 2, 5) for d in range(31, 23, -1) if time.gmtime(U(2026, 5, d, 2, 5)).tm_wday == 6)
    cases += [
        ("weekly Sunday at-slot",   "5 2 * * 0", sun,             sun - 7 * 86400, True),
        ("weekly Monday after-slot", "5 2 * * 0", sun + 32 * 3600, sun,            False),
        # malformed → legacy interval fallback (still works)
        ("malformed fallback",      "every-hour", U(2026, 5, 30, 13, 0), U(2026, 5, 30, 11, 0), True),
    ]
    fails = 0
    for label, cad, now_ts, last_ts, exp in cases:
        got = cron_due(cad, now_ts, last_ts)
        if got != exp:
            fails += 1
            print(f"FAIL [{label}] cad='{cad}' got={got} exp={exp}")
        else:
            print(f"pass [{label}]")
    print(f"cron_due PAT: {len(cases) - fails}/{len(cases)} pass / {fails} fail")
    return 0 if fails == 0 else 1


if __name__ == "__main__":
    # --help/-h MUST NOT dispatch (Aster 2026-06-02 defect: --help 反而 dispatch 了 3 個 due job).
    if len(sys.argv) > 1 and sys.argv[1] in ("--help", "-h", "help"):
        print(__doc__.strip() if __doc__ else "BH-CNS Cron Dispatcher")
        print("\nUsage:\n  bh-cns-cron-dispatcher.py            # dispatch due jobs (cron entrypoint)"
              "\n  bh-cns-cron-dispatcher.py --self-test  # cron_due PAT, no dispatch"
              "\n  bh-cns-cron-dispatcher.py --help       # this help, no dispatch")
        raise SystemExit(0)
    if len(sys.argv) > 1 and sys.argv[1] in ("self-test", "--self-test", "selftest"):
        raise SystemExit(self_test())
    _lock = acquire_dispatch_lock()
    if _lock is None:
        print("BH_CNS_CRON_DISPATCH skipped=already-running")
        raise SystemExit(0)
    try:
        n = dispatch_once()
        print(f"BH_CNS_CRON_DISPATCH dispatched={n}")
    finally:
        release_dispatch_lock(_lock)
