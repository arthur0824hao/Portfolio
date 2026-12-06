#!/usr/bin/env python3
"""bh engine — the per-host bh.cron executor (canon mem68432: all BH scheduling is bh.cron run by
bh-engine; if bh-engine is down, all BH scheduling is down).

  bh engine run      [--host H] [--once] [--shadow]  motor: resident scheduler (single instance per host);
                                                   --shadow journals due decisions and spawns nothing
  bh engine sense    [--host H] [--json]           sensor: engine alive? heartbeat age, jobs due, last
                                                   results, breakers, registry health, guardian state
  bh engine status   [--host H] --json             compact machine status (same facts as sense)
  bh engine tui      [--host H] [--once]           live terminal dashboard (read-only)
  bh engine compile  [--host H] [--json]           lint/compile .bh/config/bh-cron.d (read-only)
  bh engine trigger  <job> [--host H] --apply      run a job now through the engine (gate still applies)
  bh engine breaker-reset <job> [--host H] --apply close an open per-job breaker
  bh engine release  <job> [--host H] --apply      release a resident held on a hold exit code
  bh engine admit    <job> [--host H] --apply      run the job's NCS; a pass admits a gated job
  bh engine admit    --changed [--host H] --apply re-admit every active gated job whose NCS changed since
                                                   admission (the engine also Threads the owner once per job+NCS sha)
  bh engine handover <job> --to weaver [--stage shadow|disable|revert] [--receipt P] [--apply]
                                                   bh.cron -> Weaver standing migration (G23b=A): disable
                                                   only with a valid Weaver acceptance receipt for this
                                                   exact job + canonical sha (fail-closed)
  bh engine handover-status [--json]               per-job migration state (bh-engine-active / weaver-shadow /
                                                   weaver-accepted / bh-engine-disabled)
  bh engine job-sha  <job>                         canonical job sha256 (contract bh/job-table/v1)
  bh engine guardian status|reset|install [--host H] [--apply]
                                                   the single system-cron line that keeps the engine alive

All runtime paths are under $HOME and come only from runtime_paths() in bh-engine-guardian.py: the
single-instance lock ~/.local/state/bh/bh-engine/locks/engine.<host>.lock and the engine
state/heartbeat ~/.local/state/bh/bh-engine/*.<host>.* (host-scoped names: node-b/node-x share an NFS HOME).
Jobs run with the host's own Work-memory PG route (.bh/scripts/lib/workmem_pg.py) and TMPDIR under $HOME. Work mirrors: heartbeat
.bh/sentinel-state/bh-engine.<host>.heartbeat.json, journal .bh/sentinel-log/bh-engine.<host>.journal.jsonl
(5 x 10 MB), legacy per-job markers .bh/sentinel-state/cron-dispatch/<job>.last and
.bh/sentinel-log/cron/<job>.{log,status.yaml} so existing sensors keep working.
Kill switches: .bh/config/bh-engine.disabled (all dispatch) and .bh/config/bh-engine.<job>.disabled.

On-demand residents (`activation: demand`, bh_cron.py): the engine starts the resident when its demand file
(bh/engine-demand/v1, under $HOME) carries a new wake (wake_seq changed) or open connections, and stops it
(SIGTERM to the process group) once connections stayed zero for idle_stop_sec. All idle / staleness arithmetic
runs on the engine's own monotonic clock: a source is stale (zero connections) when its written_at has not
changed for demand.stale_sec of engine time, so a wall-clock step (WSL resume, resync) neither kills a card that
is in use nor hides a new wake. A dead writer never keeps a card awake. At most BH_ENGINE_DEMAND_CAP (default 3)
demand residents are awake at once; a wake beyond the cap is BUSY. A demand resident that exits 0 by itself
within BH_ENGINE_DEMAND_MIN_UPTIME (30 s) is treated like any resident exit (backoff + restart window), so an
app that keeps exiting cleanly cannot respawn every tick. The engine publishes SLEEPING / RUNNING / BUSY / HELD /
BREAKER_OPEN / BACKOFF to demand.state_file and journals resident-wake / resident-sleep {idle_sec} (the
acceptance evidence for idle sleep).
"""
from __future__ import annotations

import argparse
import fcntl
import getpass
import hashlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORK = Path(os.environ.get("WORK_ROOT") or HERE.parents[2]).resolve()
_spec = importlib.util.spec_from_file_location("bh_cron", HERE / "bh_cron.py")
bh_cron = importlib.util.module_from_spec(_spec)
assert _spec and _spec.loader
_spec.loader.exec_module(bh_cron)
_gspec = importlib.util.spec_from_file_location("bh_engine_guardian_paths", HERE / "bh-engine-guardian.py")
_guardian = importlib.util.module_from_spec(_gspec)
assert _gspec and _gspec.loader
_gspec.loader.exec_module(_guardian)
runtime_paths = _guardian.runtime_paths
_hspec = importlib.util.spec_from_file_location("bh_engine_handover", HERE / "bh_engine_handover.py")
handover_mod = importlib.util.module_from_spec(_hspec)
assert _hspec and _hspec.loader
_hspec.loader.exec_module(handover_mod)

VERSION = "bh-engine/1"
HEARTBEAT_SEC = 15
JOB_CAP = int(os.environ.get("BH_ENGINE_JOB_CAP", "4"))
PSI_MAX = float(os.environ.get("BH_ENGINE_PSI_MAX", "80"))        # cpu some avg60 %
LOAD_RATIO_MAX = float(os.environ.get("BH_ENGINE_LOAD_MAX", "0.85"))  # fallback without PSI
KILL_GRACE_SEC = 10
DEMAND_CAP = int(os.environ.get("BH_ENGINE_DEMAND_CAP", "3"))
DEMAND_MIN_UPTIME = float(os.environ.get("BH_ENGINE_DEMAND_MIN_UPTIME", "30"))
JOB_LOG_CAP = 5 * 1024 * 1024
JOURNAL_CAP = 10 * 1024 * 1024
JOURNAL_KEEP = 5
NOTICE_INTERVAL_SEC = 3600
NOTICE_TIMEOUT_SEC = 180


def utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def default_host() -> str:
    """Resolve this machine to its slot host name via bh-engine-clusters host_aliases."""
    name = socket.gethostname().split(".")[0].lower()
    try:
        import yaml
        clusters = yaml.safe_load((WORK / ".bh/config/bh-engine-clusters.yaml").read_text()) or {}
        for entry in (clusters.get("clusters") or {}).values():
            aliases = [str(a).lower() for a in entry.get("host_aliases") or []]
            if name in aliases:
                return name
    except Exception:
        pass
    return name


def host_prime_seat(host: str) -> str:
    try:
        import yaml
        clusters = yaml.safe_load((WORK / ".bh/config/bh-engine-clusters.yaml").read_text()) or {}
        for entry in (clusters.get("clusters") or {}).values():
            if host in [str(a) for a in entry.get("host_aliases") or []]:
                ident = str(entry.get("prime_identity") or "")
                if ".prime." in ident:
                    return ident.rsplit(".prime.", 1)[1].lower()
    except Exception:
        pass
    return "raven"


def state_dir() -> Path:
    return runtime_paths("-")["state_dir"]


def lock_path(host: str) -> Path:
    return runtime_paths(host)["engine_lock"]


def host_pg_env(work: Path) -> dict:
    """This host's own Work-memory PG route for jobs (mem68464; resolver .bh/scripts/lib/workmem_pg.py)."""
    try:
        spec = importlib.util.spec_from_file_location("workmem_pg", work / ".bh/scripts/lib/workmem_pg.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        r = mod.resolve()
    except Exception as exc:  # the route is data for jobs; its absence is journaled, not fatal
        return {"_error": repr(exc)[:200]}
    env = {"PGHOST": str(r["host"]), "PGPORT": str(r["port"]), "SKILL_PGDATABASE": "Work-memory",
           "BH_PG_ROUTE_SOURCE": str(r.get("source", ""))}
    if r.get("user"):
        env["PGUSER"] = str(r["user"])
    return env


def atomic_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(3)}.tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def rotate(path: Path, cap: int, keep: int) -> None:
    try:
        if path.stat().st_size < cap:
            return
    except FileNotFoundError:
        return
    for i in range(keep - 1, 0, -1):
        older = path.with_name(f"{path.name}.{i}")
        if i == keep - 1:
            older.unlink(missing_ok=True)
        prev = path.with_name(f"{path.name}.{i - 1}") if i > 1 else path
        if prev.exists():
            os.replace(prev, older)


def cpu_pressure() -> tuple[float, float, str]:
    """(value, threshold, source). PSI is preferred: WSL2 loadavg counts D-state 9p threads
    (node-a 2026-09-30: load 20.7 on 8 cpus while 41% idle, PSI cpu some avg60 = 20.9%)."""
    try:
        for line in Path("/proc/pressure/cpu").read_text().splitlines():
            if line.startswith("some "):
                fields = dict(kv.split("=") for kv in line.split()[1:])
                return float(fields["avg60"]), PSI_MAX, "psi-cpu-some-avg60"
    except (OSError, KeyError, ValueError):
        pass
    load1 = os.getloadavg()[0]
    return load1 / (os.cpu_count() or 1), LOAD_RATIO_MAX, "loadavg-per-cpu"


def proc_cmdline(pid: int) -> list[str]:
    try:
        return [a.decode(errors="replace") for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if a]
    except OSError:
        return []


def is_engine_cmdline(argv: list[str], host: str, marker: str = "bh-engine.py") -> bool:
    if not any(a.endswith(marker) for a in argv) or "run" not in argv:
        return False
    return "--host" in argv and argv[argv.index("--host") + 1:argv.index("--host") + 2] == [host]


class Engine:
    def __init__(self, host: str, work: Path = WORK, sdir: Path | None = None, lock: Path | None = None,
                 notify_cmd: list[str] | None = None, cron_dir: Path | None = None, shadow: bool = False):
        self.host = host
        self.shadow = shadow
        self.work = Path(work)
        self.sdir = sdir or state_dir()
        self.lock = lock or lock_path(host)
        self.tmp_dir = runtime_paths(host)["tmp_dir"]
        self.pg_env: dict = {}
        self.pg_env_at = 0.0
        self.cron_dir = cron_dir
        self.notify_cmd = notify_cmd or json.loads(os.environ.get("BH_ENGINE_NOTIFY_CMD", "null") or "null") \
            or ["bh", "thread-notice"]
        self.sender = host_prime_seat(host)
        self.sdir.mkdir(parents=True, exist_ok=True)
        (self.sdir / "requests").mkdir(exist_ok=True)
        self.state_file = self.sdir / (f"engine-state.{host}.shadow.json" if shadow else f"engine-state.{host}.json")
        self.heartbeat_file = self.sdir / f"heartbeat.{host}.json"
        self.last_good_file = self.sdir / f"last-good-registry.{host}.json"
        self.admissions_file = self.sdir / f"admissions.{host}.json"
        self.heartbeat_mirror = self.work / f".bh/sentinel-state/bh-engine.{host}.heartbeat.json"
        self.alarm_file = self.work / f".bh/sentinel-state/bh-engine.{host}.alarm.json"
        self.journal_file = self.work / f".bh/sentinel-log/bh-engine.{host}.journal.jsonl"
        self.marker_dir = self.work / ".bh/sentinel-state/cron-dispatch"
        self.log_dir = self.work / ".bh/sentinel-log/cron"
        self.state = read_json(self.state_file, None) or {"jobs": {}, "notices": {}}
        self.state.setdefault("jobs", {})
        self.state.setdefault("notices", {})
        self.registry: dict = {"jobs": [], "sha256": None}
        self.registry_source = "none"
        self.registry_fp = None
        self.bad_fp = None
        self.running: dict[str, dict] = {}      # job name -> {proc, started, handles, timed_out, kill_at}
        self.notices: list[dict] = []           # in-flight notice subprocesses
        self.skip_reason: dict[str, str] = {}
        self.cron_cache: dict[str, tuple] = {}
        self.started_at = time.time()
        self.last_heartbeat = 0.0
        self.stopping = False
        self.lock_fh = None
        self.dirty = False
        self.handover = handover_mod.DisabledView(self.work, cron_dir)
        self.handover_invalid: dict[str, list[str]] = {}
        self.mono = time.monotonic             # demand bookkeeping clock (PATs substitute a fake one)
        self.demand_mem: dict[str, dict] = {}  # job -> in-memory demand observations (monotonic)

    # ---------- journal / alarms ----------
    def journal(self, event: str, **fields) -> None:
        line = {"ts": utc_iso(), "host": self.host, "event": event, **fields}
        try:
            self.journal_file.parent.mkdir(parents=True, exist_ok=True)
            rotate(self.journal_file, JOURNAL_CAP, JOURNAL_KEEP)
            with self.journal_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(line, ensure_ascii=False, sort_keys=True) + "\n")
        except OSError:
            pass

    def alarm(self, kind: str, detail: str) -> None:
        body = {"ts": utc_iso(), "host": self.host, "severity": "P0", "kind": kind, "detail": detail}
        try:
            atomic_json(self.alarm_file, body)
            with (self.work / ".bh/sentinel-log/cron-dispatch.log").open("a", encoding="utf-8") as fh:
                fh.write(f"[{body['ts']}] P0 BH-ENGINE {kind} host={self.host}: {detail}\n")
        except OSError:
            pass
        self.journal("alarm", kind=kind, detail=detail)
        self.notify(self.sender, f"engine-{kind}", f"bh-engine P0 {kind} on {self.host}",
                    f"bh-engine on {self.host} raised P0 `{kind}`.\n\n{detail}\n\n"
                    f"Sense: `bh engine sense --host {self.host}`.\n")

    def clear_alarm(self) -> None:
        if self.alarm_file.exists():
            self.alarm_file.unlink(missing_ok=True)
            self.journal("alarm-cleared")

    def notify(self, seat: str, key: str, title: str, body: str) -> None:
        """Failure sink = Thread to the owning seat, rate-limited to 1/hour per key."""
        now = time.time()
        last = self.state["notices"].get(key, 0)
        if now - last < NOTICE_INTERVAL_SEC:
            return
        self.state["notices"][key] = now
        self.dirty = True
        ndir = self.sdir / "notices"
        ndir.mkdir(exist_ok=True)
        body_file = ndir / f"{self.host}.{int(now)}.{secrets.token_hex(3)}.md"
        body_file.write_text(f"# {title}\n\n{body}", encoding="utf-8")
        request_id = f"bh-engine-{self.host}-{int(now)}"
        argv = list(self.notify_cmd) + ["--kind", "Agent", "--recipient", seat.capitalize(),
                                        "--sender", self.sender.capitalize(), "--request-id", request_id,
                                        "--topic", "bh-engine-notice", "--notice-kind", "NOTICE",
                                        "--body-file", str(body_file)]
        try:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, cwd=str(self.work), start_new_session=True,
                                    env=dict(os.environ, WORK_ROOT=str(self.work)))
            self.notices.append({"proc": proc, "started": now, "key": key, "seat": seat, "body": body_file})
            self.journal("notice-sent", key=key, seat=seat, request_id=request_id)
        except OSError as exc:
            self.journal("notice-failed", key=key, seat=seat, error=str(exc))

    def reap_notices(self) -> None:
        for n in list(self.notices):
            rc = n["proc"].poll()
            if rc is None and time.time() - n["started"] > NOTICE_TIMEOUT_SEC:
                try:
                    os.killpg(n["proc"].pid, signal.SIGKILL)
                except OSError:
                    pass
                rc = n["proc"].wait()
            if rc is not None:
                out, err = n["proc"].communicate()
                self.journal("notice-result", key=n["key"], seat=n["seat"], rc=rc,
                             detail=(out or err or b"").decode(errors="replace")[-400:])
                self.notices.remove(n)

    # ---------- registry ----------
    def load_registry(self, initial: bool = False) -> None:
        files = bh_cron.source_files(self.work, self.cron_dir)
        try:
            fp = bh_cron.sources_fingerprint(files, self.work, self.host)
        except OSError:
            fp = None
        if not initial and fp is not None and fp == self.bad_fp:
            return
        if not initial and fp is not None and fp == self.registry_fp:
            if self.bad_fp is not None:      # reverted to the running registry: the alarm is resolved
                self.bad_fp = None
                self.clear_alarm()
            return
        try:
            reg = bh_cron.compile_registry(self.work, self.host, self.cron_dir)
        except bh_cron.CompileError as exc:
            self.bad_fp = fp
            if initial or self.registry_source == "none":
                good = read_json(self.last_good_file, None)
                if good and good.get("sha256") and self._verify_sha(good):
                    self.registry, self.registry_source = good, "last-good"
                    self.registry_fp = good.get("sources_fingerprint")
            self.alarm("registry-compile-failed",
                       f"bh-cron.d does not compile; running {self.registry_source} registry "
                       f"sha={str(self.registry.get('sha256'))[:12]}. Errors: " + "; ".join(exc.errors[:10]))
            return
        changed = reg["sha256"] != self.registry.get("sha256")
        self.registry, self.registry_source, self.registry_fp, self.bad_fp = reg, "compiled", fp, None
        atomic_json(self.last_good_file, reg)
        self.clear_alarm()
        if changed:
            self.journal("registry-loaded", sha256=reg["sha256"],
                         jobs=[j["name"] for j in bh_cron.jobs_for_host(reg, self.host)])

    @staticmethod
    def _verify_sha(reg: dict) -> bool:
        body = {k: v for k, v in reg.items() if k not in ("sha256", "sources_fingerprint")}
        return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest() == reg.get("sha256")

    def host_jobs(self) -> list[dict]:
        jobs = [j for j in bh_cron.jobs_for_host(self.registry, self.host) if j["status"] == "active"]
        try:
            off = self.handover.refresh()
        except Exception as exc:  # fail-closed: an unreadable handover view never disables anything
            off = frozenset()
            self.skip("_handover", f"handover-view-error:{exc!r}"[:200])
        if self.handover.invalid != self.handover_invalid:
            self.handover_invalid = dict(self.handover.invalid)
            if self.handover_invalid:
                self.journal("handover-invalid", jobs=self.handover_invalid)
        for j in jobs:
            if j["name"] in off:
                self.skip(j["name"], "handover:weaver")
        return [j for j in jobs if j["name"] not in off]

    # ---------- per-job state ----------
    def js(self, name: str) -> dict:
        s = self.state["jobs"].setdefault(name, {})
        s.setdefault("consecutive_failures", 0)
        s.setdefault("runs", 0)
        s.setdefault("failures", 0)
        return s

    def admitted(self, job: dict) -> tuple[bool, str]:
        if job["gate"] == "allowed":
            return True, "allowed"
        adm = (read_json(self.admissions_file, {}) or {}).get(job["name"])
        ncs = self.work / str(bh_cron.job_ncs(job))
        try:
            sha = hashlib.sha256(ncs.read_bytes()).hexdigest()
        except OSError:
            return False, "gated:ncs-unreadable"
        if not adm or adm.get("rc") != 0:
            return False, "gated:not-admitted"
        if admission_sha(adm) != sha:
            return False, "gated:ncs-changed-since-admission"
        return True, "gated:admitted"

    def gate_skip(self, job: dict, s: dict, why: str) -> None:
        """Skip a gated job; an NCS edit since admission is never silent (2026-10-02 lesion: the
        thread-observer resident stayed down with only a journal skip line). Once per (job, ncs_sha256):
        journal gate-ncs-changed + Thread notice to the job's notify seat through the breaker notice motor."""
        self.skip(job["name"], why)
        if why != "gated:ncs-changed-since-admission":
            return
        rel = bh_cron.job_ncs(job)
        try:
            sha = hashlib.sha256((self.work / str(rel)).read_bytes()).hexdigest()
        except OSError:
            return
        if sha in (s.get("ncs_changed_alerted"), s.get("pat_changed_alerted")):   # pat_* = pre-metabolism state
            return
        s["ncs_changed_alerted"] = sha
        self.dirty = True
        adm = (read_json(self.admissions_file, {}) or {}).get(job["name"]) or {}
        self.journal("gate-ncs-changed", job=job["name"], ncs=rel, ncs_sha256=sha,
                     admitted_ncs_sha256=admission_sha(adm), kind=job["kind"])
        what = "the resident is not running" if job["kind"] == "resident" else "no run is dispatched"
        self.notify(job["notify"]["thread"], f"ncs-changed:{job['name']}:{sha[:12]}",
                    f"bh.cron gated: {job['name']} NCS changed since admission on {self.host}",
                    f"Job `{job['name']}` (owner {job['owner']}) on {self.host} is gated again: its NCS "
                    f"`{rel}` changed since admission (now sha256 {sha[:12]}, admitted "
                    f"{str(admission_sha(adm))[:12]}), so {what}.\n\n"
                    f"Re-admit (runs the NCS): `bh engine admit {job['name']} --host {self.host} --apply`\n"
                    f"or every job gated by an NCS change: `bh engine admit --changed --host {self.host} --apply`.\n")

    def due(self, job: dict, s: dict, now: float) -> bool:
        if s.get("trigger"):
            return True
        sched = job["schedule"]
        if "every_sec" in sched:
            return now - s.get("last_start", 0) >= sched["every_sec"]
        if "last_fire" not in s:           # new job: first fire is its next scheduled slot
            s["last_fire"] = now
            self.dirty = True
            return False
        minute = int(now) // 60
        key = (minute, s["last_fire"])
        cached = self.cron_cache.get(job["name"])
        if cached and cached[0] == key:
            return cached[1]
        if job["catch_up"] == "none":
            result = bh_cron.cron_matches_minute(sched["cron"], now) and s["last_fire"] < minute * 60
        else:
            result = bh_cron.cron_due(sched["cron"], now, s["last_fire"])
        self.cron_cache[job["name"]] = (key, result)
        return result

    def skip(self, name: str, reason: str) -> None:
        if self.skip_reason.get(name) != reason:
            self.skip_reason[name] = reason
            self.journal("skip", job=name, reason=reason)

    # ---------- spawning ----------
    def argv_for(self, job: dict) -> list[str]:
        ex = job["exec"]
        script = bh_cron.expand(ex["script"], self.work, self.host)
        if not script.startswith("/"):
            script = str(self.work / script)
        if ex.get("interpreter"):
            interp = [bh_cron.expand(i, self.work, self.host) for i in ex["interpreter"]]
        elif script.endswith(".py"):
            interp = [sys.executable]
        elif script.endswith(".sh"):
            interp = ["bash"]
        else:
            interp = []
        return interp + [script] + [bh_cron.expand(a, self.work, self.host) for a in ex["args"]]

    def spawn(self, job: dict, now: float) -> None:
        name = job["name"]
        s = self.js(name)
        if self.shadow:   # decision only: advance the schedule as if fired, run nothing (node-c cutover diff)
            s["last_start"] = now
            if job["kind"] == "job" and "cron" in job["schedule"]:
                s["last_fire"] = now
            s.pop("trigger", None)
            s["shadow_runs"] = s.get("shadow_runs", 0) + 1
            self.dirty = True
            self.journal("shadow-due", job=name, kind=job["kind"])
            if job["kind"] == "resident":
                s["held"] = {"rc": "shadow", "at": now}
            return
        self.log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.log_dir / f"{name}.log"
        rotate(log_path, JOB_LOG_CAP, 2)
        handles = []
        log = log_path.open("a", encoding="utf-8")
        handles.append(log)
        log.write(json.dumps({"event": "start", "job": name, "timestamp": utc_iso(), "engine_host": self.host}) + "\n")
        log.flush()
        out = log
        if job["exec"].get("stdout"):
            outp = Path(bh_cron.expand(job["exec"]["stdout"], self.work, self.host))
            outp.parent.mkdir(parents=True, exist_ok=True)
            out = outp.open("a", encoding="utf-8")
            handles.append(out)
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, WORK_ROOT=str(self.work), BH_CRON_JOB=name, BH_ENGINE_HOST=self.host,
                   BH_AGENT=os.environ.get("BH_AGENT", "bh-engine"), TMPDIR=str(self.tmp_dir))
        env.update({k: v for k, v in self.pg_env.items() if not k.startswith("_")})
        try:
            proc = subprocess.Popen(self.argv_for(job), cwd=str(self.work), stdin=subprocess.DEVNULL,
                                    stdout=out, stderr=log, env=env, start_new_session=True)
        except OSError as exc:
            for h in handles:
                h.close()
            self.finish(job, None, now, 127, f"spawn-failed: {exc}")
            return
        s["last_start"] = now
        if job["kind"] == "job" and "cron" in job["schedule"]:
            s["last_fire"] = now
        s.pop("trigger", None)
        s["running_pid"] = proc.pid
        self.dirty = True
        self.skip_reason.pop(name, None)
        self.running[name] = {"proc": proc, "started": now, "mono": time.monotonic(), "handles": handles,
                              "timed_out": False, "kill_at": None, "job": job, "dmono": self.mono()}
        try:
            self.marker_dir.mkdir(parents=True, exist_ok=True)
            (self.marker_dir / f"{name}.last").write_text(str(now))
        except OSError:
            pass
        if job["kind"] == "resident":
            self.journal("resident-start", job=name, pid=proc.pid)

    def finish(self, job: dict, run: dict | None, now: float, rc: int, detail: str = "") -> None:
        name = job["name"]
        s = self.js(name)
        started = run["started"] if run else now
        duration = round(time.monotonic() - run["mono"], 3) if run else 0.0
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with (self.log_dir / f"{name}.log").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"event": "timeout" if rc == 124 and run and run["timed_out"] else "finish",
                                     "job": name, "timestamp": utc_iso(), "exit_code": rc}) + "\n")
            (self.log_dir / f"{name}.status.yaml").write_text(
                f"job: {name}\nlast_run: '{utc_iso()}'\nexit_code: {rc}\n"
                f"log_path: {self.log_dir / (name + '.log')}\nengine_host: {self.host}\n")
        except OSError:
            pass
        s.update(last_finish=now, last_rc=rc, last_duration=duration, running_pid=None)
        s["runs"] += 1
        uptime = (self.mono() - run.get("dmono", self.mono())) if run else 0.0
        if job.get("activation") == "demand" and run and (
                run.get("idle_stop") or (rc == 0 and uptime >= DEMAND_MIN_UPTIME)):
            # An idle sleep (engine SIGTERM) or a clean exit after a real run (e.g. card-run saw a new generation)
            # is not a failure and takes no restart budget: the next tick restarts it only if demand is present.
            # A clean exit faster than DEMAND_MIN_UPTIME falls through to the normal resident path (backoff and
            # restart window): an app that keeps exiting 0 must not respawn on every tick.
            s["consecutive_failures"] = 0
            s["last_success"] = now
            s["next_start_at"] = 0
            s["last_stop_at"] = now
            self.dirty = True
            if run.get("idle_stop"):
                self.journal("resident-sleep", job=name, idle_sec=run.get("idle_sec"), pid=run["proc"].pid,
                             duration_sec=duration)
            else:
                self.journal("resident-exit", job=name, rc=rc, started_at=utc_iso(started), duration_sec=duration,
                             detail=detail or None)
            self.demand_state(job, "SLEEPING", reason="idle" if run.get("idle_stop") else f"exit rc={rc}")
            return
        if rc == 0:
            s["consecutive_failures"] = 0
            s["last_success"] = now
        else:
            s["consecutive_failures"] += 1
            s["failures"] += 1
        self.dirty = True
        self.journal("run" if job["kind"] == "job" else "resident-exit", job=name, rc=rc,
                     started_at=utc_iso(started), duration_sec=duration, detail=detail or None)
        if job["kind"] == "resident":
            self.after_resident_exit(job, s, now, rc)
        elif rc != 0 and s["consecutive_failures"] >= job["max_consecutive_failures"]:
            self.open_breaker(job, s, now, f"{s['consecutive_failures']} consecutive failures, last rc={rc}")

    def open_breaker(self, job: dict, s: dict, now: float, reason: str) -> None:
        s["breaker"] = {"open": True, "opened_at": now, "reason": reason}
        self.dirty = True
        self.journal("breaker-open", job=job["name"], reason=reason)
        cool = job["breaker_cooldown_sec"]
        self.notify(job["notify"]["thread"], f"breaker:{job['name']}",
                    f"bh.cron breaker open: {job['name']} on {self.host}",
                    f"Job `{job['name']}` (owner {job['owner']}) on {self.host} was paused by the engine: "
                    f"{reason}.\n\nLog: `.bh/sentinel-log/cron/{job['name']}.log`.\n"
                    + (f"The engine retries once after {cool}s (half-open).\n" if cool else
                       f"Resume after fixing: `bh engine breaker-reset {job['name']} --host {self.host} --apply`.\n"))

    def breaker_blocks(self, job: dict, s: dict, now: float) -> bool:
        b = s.get("breaker") or {}
        if not b.get("open"):
            return False
        cool = job["breaker_cooldown_sec"]
        if cool and now - b.get("opened_at", now) >= cool:
            b["open"] = False
            b["half_open_at"] = now
            s["consecutive_failures"] = max(0, job["max_consecutive_failures"] - 1)  # one more failure re-opens
            self.dirty = True
            self.journal("breaker-half-open", job=job["name"])
            return False
        return True

    def after_resident_exit(self, job: dict, s: dict, now: float, rc: int) -> None:
        r = job["restart"]
        s["last_stop_at"] = now
        if rc in r["hold_exit_codes"]:
            s["held"] = {"rc": rc, "at": now}
            self.journal("resident-held", job=job["name"], rc=rc)
            self.demand_state(job, "HELD", rc=rc)
            return
        self.demand_state(job, "BACKOFF", rc=rc)
        window = [t for t in s.get("restarts", []) if now - t < r["window_sec"]]
        if len(window) >= r["max_restarts"]:
            self.open_breaker(job, s, now, f"{len(window)} restarts within {r['window_sec']}s, last rc={rc}")
            return
        delay = r["backoff_sec"][min(len(window), len(r["backoff_sec"]) - 1)]
        window.append(now)
        s["restarts"] = window
        s["next_start_at"] = now + delay

    # ---------- on-demand residents ----------
    def demand_read(self, job: dict, now: float) -> dict:
        """Combine the demand file's sources on the engine's monotonic clock.

        Per source the engine remembers when it last saw written_at CHANGE (monotonic arrival). A source is stale
        once that arrival is older than stale_sec; a source seen for the first time is aged by its wall-clock
        written_at (so a demand file left over from before an engine restart counts as stale). Connections of
        fresh sources are summed; `nonzero_mono` is the last engine time any source still had connections.
        A wake is a change of wake_seq (wake_at for writers without one); `wake_new` is True only for a wake this
        engine has not handled yet."""
        d = job["demand"]
        path = Path(bh_cron.expand(d["file"], self.work, self.host))
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        m = self.mono()
        mem = self.demand_mem.setdefault(job["name"], {"seen": {}, "nonzero_mono": None, "wake_mono": None})
        connections, stale = 0, []
        nonzero = mem.get("nonzero_mono")
        for src, v in (raw.get("sources") or {}).items():
            if not isinstance(v, dict):
                continue
            try:
                n = max(0, int(v.get("connections") or 0))
                written = float(v.get("written_at") or 0)
                lnz = float(v.get("last_nonzero_at") or 0)
            except (TypeError, ValueError):
                continue
            prior = mem["seen"].get(src)
            if prior is None:
                arrival = m - min(max(0.0, now - written), 10 * d["stale_sec"])   # first sight: age by wall clock
            elif prior[0] != written:
                arrival = m                                                       # a fresh write just arrived
            else:
                arrival = prior[1]
            mem["seen"][src] = (written, arrival)
            if n > 0:
                cand = m if m - arrival <= d["stale_sec"] else arrival            # stale: zero from its last write
            elif lnz:
                cand = arrival - min(max(0.0, written - lnz), 10 * d["stale_sec"] + job["idle_stop_sec"])
            else:
                cand = None
            if cand is not None:
                nonzero = cand if nonzero is None else max(nonzero, cand)
            if m - arrival > d["stale_sec"]:
                stale.append(src)
                continue
            connections += n
        mem["nonzero_mono"] = nonzero
        try:
            wake_at = float(raw.get("wake_at") or 0)
        except (TypeError, ValueError):
            wake_at = 0.0
        marker = raw.get("wake_seq")
        # Compared for equality only (never ordered by time). wake_at rides along so a demand file recreated from
        # scratch (wake_seq restarting at 1) can never collide with a wake handled before it.
        marker = f"seq:{marker}:{wake_at!r}" if marker is not None else (f"at:{wake_at!r}" if wake_at else None)
        s = self.js(job["name"])
        wake_new = False
        if marker is not None and marker != mem.get("wake_marker"):
            if "wake_marker" not in mem:
                # First read by this engine process: a wake it (or a previous engine) already handled is old; an
                # unhandled one counts only while it is fresh by the wall clock (a stale demand file never starts
                # anything).
                if marker != s.get("wake_marker_handled") and abs(now - wake_at) <= d["stale_sec"]:
                    wake_new = True
                    mem["wake_mono"] = m - max(0.0, now - wake_at)
            else:
                wake_new = True                       # observed live: a genuine new request, whatever the wall clock
                mem["wake_mono"] = m
            mem["wake_marker"] = marker
        elif (marker is not None and mem.get("pending_wake") == marker and mem.get("wake_mono") is not None
              and m - mem["wake_mono"] <= d["stale_sec"]):
            wake_new = True                           # not served yet (e.g. BUSY at the cap): still a fresh request
        if wake_new:
            mem["pending_wake"] = marker
        return {"connections": connections, "nonzero_mono": nonzero, "wake_mono": mem.get("wake_mono"),
                "wake_at": wake_at, "wake_marker": marker, "wake_new": wake_new, "stale_sources": stale,
                "path": str(path), "mono": m}

    def demand_handled(self, job: dict, marker) -> None:
        mem = self.demand_mem.setdefault(job["name"], {"seen": {}, "nonzero_mono": None, "wake_mono": None})
        mem.pop("pending_wake", None)
        if marker is not None:
            s = self.js(job["name"])
            if s.get("wake_marker_handled") != marker:
                s["wake_marker_handled"] = marker
                self.dirty = True

    def demand_state(self, job: dict, state: str, **fields) -> None:
        if job.get("activation") != "demand" or self.shadow:
            return
        path = Path(bh_cron.expand(job["demand"]["state_file"], self.work, self.host))
        s = self.js(job["name"])
        prior = s.get("demand_state") or {}
        if prior.get("state") == state and prior.get("pid") == fields.get("pid"):
            return
        body = {"schema": "bh/engine-demand-state/v1", "job": job["name"], "host": self.host, "state": state,
                "since": time.time(), "engine_pid": os.getpid(), **fields}
        s["demand_state"] = {"state": state, "pid": fields.get("pid")}
        self.dirty = True
        try:
            atomic_json(path, body)
        except OSError:
            pass

    def demand_running(self) -> int:
        return sum(1 for r in self.running.values() if r["job"].get("activation") == "demand")

    def demand_idle_check(self, job: dict, s: dict, run: dict, now: float) -> None:
        if run.get("idle_stop") or run["timed_out"]:
            return
        d = self.demand_read(job, now)
        # Any wake written while the resident runs is already satisfied by it: mark it handled, so only a wake
        # written AFTER an idle stop starts it again.
        if d["wake_new"]:
            self.demand_handled(job, d["wake_marker"])
        if d["connections"] > 0:
            return
        refs = [run.get("dmono", d["mono"])] + [x for x in (d["nonzero_mono"], d["wake_mono"]) if x is not None]
        idle = d["mono"] - max(refs)
        if idle >= job["idle_stop_sec"]:
            run["idle_stop"] = True
            run["idle_sec"] = round(idle, 1)
            run["timed_out"] = True                  # reuse the SIGTERM -> grace -> SIGKILL path in reap()
            run["kill_at"] = time.monotonic() + KILL_GRACE_SEC
            self._signal(run["proc"], signal.SIGTERM)
            self.journal("resident-idle-stop", job=job["name"], idle_sec=round(idle, 1),
                         stale_sources=d["stale_sources"] or None)

    def demand_wanted(self, job: dict, s: dict, now: float) -> dict | None:
        """Wake reason when a sleeping demand resident should start, else None."""
        d = self.demand_read(job, now)
        if d["wake_new"]:
            return {"reason": "wake", **d}
        if d["connections"] > 0:
            return {"reason": "connections", **d}
        return None

    # ---------- reaping / timeouts ----------
    def reap(self, now: float) -> None:
        for name, run in list(self.running.items()):
            proc, job = run["proc"], run["job"]
            rc = proc.poll()
            if rc is None and job["kind"] == "resident" and run.get("idle_stop"):
                if time.monotonic() >= run["kill_at"]:
                    self._signal(proc, signal.SIGKILL)
                continue
            if rc is None and job["kind"] == "job":
                elapsed = time.monotonic() - run["mono"]
                if not run["timed_out"] and elapsed > job["timeout_sec"]:
                    run["timed_out"] = True
                    run["kill_at"] = time.monotonic() + KILL_GRACE_SEC
                    self._signal(proc, signal.SIGTERM)
                elif run["timed_out"] and time.monotonic() >= run["kill_at"]:
                    self._signal(proc, signal.SIGKILL)
                continue
            if rc is None:
                continue
            for h in run["handles"]:
                h.close()
            del self.running[name]
            if run.get("idle_stop"):
                self.finish(job, run, now, 0, "idle-stop")
                continue
            self.finish(job, run, now, 124 if run["timed_out"] else (rc if rc >= 0 else 128 - rc))

    @staticmethod
    def _signal(proc: subprocess.Popen, sig: int) -> None:
        try:
            os.killpg(proc.pid, sig)
        except OSError:
            pass

    # ---------- requests (CLI -> running engine) ----------
    def consume_requests(self) -> None:
        for req_path in sorted((self.sdir / "requests").glob(f"{self.host}.*.json")):
            try:
                req = json.loads(req_path.read_text())
            except (OSError, ValueError):
                req = {}
            req_path.unlink(missing_ok=True)
            name, op = req.get("job"), req.get("op")
            if not name or op not in ("trigger", "breaker-reset", "release"):
                self.journal("request-invalid", request=req)
                continue
            s = self.js(name)
            if op == "trigger":
                s["trigger"] = True
            elif op == "breaker-reset":
                s["breaker"] = {"open": False, "reset_at": time.time()}
                s["consecutive_failures"] = 0
                s["restarts"] = []
            elif op == "release":
                s.pop("held", None)
                s["next_start_at"] = 0
            self.dirty = True
            self.journal("request", op=op, job=name, by=req.get("by"))

    # ---------- main tick ----------
    def refresh_pg_env(self) -> None:
        if time.monotonic() - self.pg_env_at < 600 and self.pg_env_at:
            return
        self.pg_env_at = time.monotonic()
        env = host_pg_env(self.work)
        if env != self.pg_env:
            self.pg_env = env
            self.journal("pg-route", **{k.lower(): v for k, v in env.items()})

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.refresh_pg_env()
        self.load_registry()
        self.consume_requests()
        self.reap(now)
        self.reap_notices()
        if self.stopping:
            return
        paused_all = (self.work / ".bh/config/bh-engine.disabled").exists()
        jobs = self.host_jobs()
        active_jobs = sum(1 for r in self.running.values() if r["job"]["kind"] == "job")
        pressure = None
        for job in jobs:
            name = job["name"]
            s = self.js(name)
            if name in self.running:
                if job["kind"] == "job" and self.due(job, s, now):
                    self.skip(name, "concurrency:previous-run-alive")
                elif job.get("activation") == "demand":
                    self.demand_idle_check(job, s, self.running[name], now)
                continue
            if paused_all:
                self.skip(name, "kill-switch:bh-engine.disabled")
                continue
            if (self.work / f".bh/config/bh-engine.{name}.disabled").exists():
                self.skip(name, "kill-switch:job")
                continue
            if self.breaker_blocks(job, s, now):
                self.skip(name, "breaker-open")
                self.demand_state(job, "BREAKER_OPEN")
                continue
            if job["kind"] == "resident":
                if s.get("held"):
                    self.skip(name, f"held:rc={s['held']['rc']}")
                    continue
                if now < s.get("next_start_at", 0):
                    continue
                ok, why = self.admitted(job)
                if not ok:
                    self.gate_skip(job, s, why)
                    continue
                if job.get("activation") == "demand":
                    want = self.demand_wanted(job, s, now)
                    if want is None:
                        self.demand_state(job, "SLEEPING")
                        continue
                    if self.demand_running() >= DEMAND_CAP:
                        self.skip(name, f"demand-cap {self.demand_running()}>={DEMAND_CAP}")
                        self.demand_state(job, "BUSY", cap=DEMAND_CAP)
                        continue
                    self.demand_handled(job, want["wake_marker"])
                    self.spawn(job, now)
                    if name in self.running:
                        self.journal("resident-wake", job=name, reason=want["reason"],
                                     connections=want["connections"], pid=self.running[name]["proc"].pid)
                        self.demand_state(job, "RUNNING", pid=self.running[name]["proc"].pid)
                    continue
                self.spawn(job, now)
                continue
            if not self.due(job, s, now):
                continue
            ok, why = self.admitted(job)
            if not ok:
                self.gate_skip(job, s, why)
                continue
            if active_jobs >= JOB_CAP:
                self.skip(name, f"storm:job-cap {active_jobs}>={JOB_CAP}")
                continue
            if job["storm_policy"] != "critical":
                if pressure is None:
                    pressure = cpu_pressure()
                if pressure[0] > pressure[1]:
                    self.skip(name, f"storm:{pressure[2]}={pressure[0]:.1f}>{pressure[1]}")
                    continue
            self.spawn(job, now)
            active_jobs += 1
        # Resident / running jobs whose registry entry disappeared or was disabled are stopped.
        wanted = {j["name"] for j in jobs}
        for name, run in list(self.running.items()):
            if name not in wanted and run["job"]["kind"] == "resident" and not run["timed_out"]:
                run["timed_out"] = True
                run["kill_at"] = time.monotonic() + KILL_GRACE_SEC
                self._signal(run["proc"], signal.SIGTERM)
                self.journal("resident-stop", job=name, reason="removed-or-disabled")

    def save_state(self, force: bool = False) -> None:
        if self.dirty or force:
            atomic_json(self.state_file, self.state)
            self.dirty = False

    def heartbeat(self, force: bool = False, state: str = "running") -> None:
        now = time.time()
        if not force and now - self.last_heartbeat < HEARTBEAT_SEC:
            return
        self.last_heartbeat = now
        hb = {"schema": "bh/engine-heartbeat/v1", "version": VERSION, "pid": os.getpid(), "host": self.host,
              "state": state, "started_at": utc_iso(self.started_at), "ts": utc_iso(now), "epoch": now,
              "registry_sha": self.registry.get("sha256"), "registry_source": self.registry_source,
              "jobs_running": sorted(self.running), "last_tick": utc_iso(now), "work_root": str(self.work),
              "mode": "shadow" if self.shadow else "live", "lock": str(self.lock),
              "pg_route": {k: v for k, v in self.pg_env.items() if k in ("PGHOST", "PGPORT", "PGUSER", "_error")},
              "tmpdir": str(self.tmp_dir)}
        atomic_json(self.heartbeat_file, hb)
        try:
            atomic_json(self.heartbeat_mirror, hb)
        except OSError:
            pass

    # ---------- lifecycle ----------
    def acquire(self) -> bool:
        self.lock.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.lock, "a+")
        for attempt in range(10):   # a sense/guardian probe holds the lock for microseconds only
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if attempt == 9:
                    fh.close()
                    return False
                time.sleep(0.2)
        fh.seek(0)
        fh.truncate()
        fh.write(json.dumps({"pid": os.getpid(), "host": self.host, "started_at": utc_iso()}) + "\n")
        fh.flush()
        self.lock_fh = fh
        return True

    def shutdown(self) -> None:
        self.stopping = True
        for run in self.running.values():
            self._signal(run["proc"], signal.SIGTERM)
        deadline = time.monotonic() + 15
        while self.running and time.monotonic() < deadline:
            self.reap(time.time())
            time.sleep(0.2)
        for run in list(self.running.values()):
            self._signal(run["proc"], signal.SIGKILL)
        end = time.monotonic() + 5
        while self.running and time.monotonic() < end:
            self.reap(time.time())
            time.sleep(0.1)
        self.save_state(force=True)
        self.heartbeat(force=True, state="stopped")
        self.journal("engine-stop", pid=os.getpid())

    def run(self, once: bool = False, tick_sec: float = 1.0, max_seconds: float | None = None) -> int:
        if not self.acquire():
            print(f"bh-engine: already running on {self.host} (lock {self.lock})", file=sys.stderr)
            return 75

        def on_term(_sig, _frm):
            self.stopping = True

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_term)
        signal.signal(signal.SIGHUP, lambda *_: setattr(self, "registry_fp", None))
        self.journal("engine-start", pid=os.getpid(), version=VERSION, lock=str(self.lock))
        self.load_registry(initial=True)
        if not self.registry.get("jobs"):
            self.alarm("registry-empty", "no compiled or last-good registry: nothing is scheduled on this host")
        begin = time.monotonic()
        try:
            while not self.stopping:
                self.tick()
                self.save_state()
                self.heartbeat()
                if once:
                    while self.running and time.monotonic() - begin < 600:
                        time.sleep(0.2)
                        self.reap(time.time())
                        self.reap_notices()
                    break
                if max_seconds is not None and time.monotonic() - begin > max_seconds:
                    break
                time.sleep(tick_sec)
        finally:
            self.shutdown()
        return 0


# ---------------------------------------------------------------- sensing
def lock_holder(lock: Path) -> dict:
    """Probe the host-local engine lock without taking it for longer than the probe."""
    if not lock.exists():
        return {"held": False}
    try:
        fh = open(lock, "a+")
    except OSError as exc:
        return {"held": None, "error": str(exc)}
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fh, fcntl.LOCK_UN)
        return {"held": False}
    except OSError:
        fh.seek(0)
        try:
            info = json.loads(fh.read() or "{}")
        except ValueError:
            info = {}
        return {"held": True, **info}
    finally:
        fh.close()


def next_due_text(job: dict, s: dict, now: float) -> str:
    sched = job["schedule"]
    if job["kind"] == "resident":
        return "resident"
    if "every_sec" in sched:
        return utc_iso(max(now, s.get("last_start", 0) + sched["every_sec"]))
    for i in range(1, 8 * 24 * 60 + 1):
        t = (int(now) // 60 + i) * 60
        if bh_cron.cron_matches_minute(sched["cron"], t):
            return utc_iso(t)
    return "beyond-8d"


def admission_sha(adm: dict) -> str | None:
    """Pinned NCS sha of an admission; admissions written before the PAT -> NCS metabolism carry pat_sha256."""
    return adm.get("ncs_sha256") or adm.get("pat_sha256")


def _admitted(work: Path, job: dict, adms: dict) -> bool:
    return _gate_state(work, job, adms) == "admitted"


def _gate_state(work: Path, job: dict, adms: dict) -> str | None:
    """None (allowed) | admitted | not-admitted | ncs-changed | ncs-unreadable -- same rules as Engine.admitted."""
    if job["gate"] != "gated":
        return None
    adm = adms.get(job["name"]) or {}
    try:
        sha = hashlib.sha256((work / str(bh_cron.job_ncs(job))).read_bytes()).hexdigest()
    except OSError:
        return "ncs-unreadable"
    if not adm or adm.get("rc") != 0:
        return "not-admitted"
    return "admitted" if admission_sha(adm) == sha else "ncs-changed"


def sense(host: str, work: Path = WORK, cron_dir: Path | None = None) -> dict:
    sdir = state_dir()
    now = time.time()
    hb = read_json(sdir / f"heartbeat.{host}.json", None)
    holder = lock_holder(lock_path(host))
    pid = holder.get("pid")
    alive = bool(holder.get("held") and pid and is_engine_cmdline(proc_cmdline(pid), host))
    age = round(now - hb["epoch"], 1) if hb and hb.get("epoch") else None
    try:
        reg = bh_cron.compile_registry(work, host, cron_dir)
        registry = {"ok": True, "sha256": reg["sha256"], "errors": []}
    except bh_cron.CompileError as exc:
        reg = ({"jobs": []} if cron_dir is not None else
               read_json(sdir / f"last-good-registry.{host}.json", {"jobs": []})) or {"jobs": []}
        registry = {"ok": False, "sha256": None, "errors": exc.errors, "last_good_sha256": reg.get("sha256")}
    state = read_json(sdir / f"engine-state.{host}.json", {"jobs": {}}) or {"jobs": {}}
    adms = read_json(sdir / f"admissions.{host}.json", {}) or {}
    hand = handover_mod.effective(work, raws=handover_mod.raw_jobs(work, cron_dir))
    jobs = []
    for job in bh_cron.jobs_for_host(reg, host):
        s = state["jobs"].get(job["name"], {})
        jobs.append({
            "name": job["name"], "kind": job["kind"], "status": job["status"], "owner": job["owner"],
            "schedule": job["schedule"].get("cron") or job["schedule"].get("every") or "resident",
            "gate": job["gate"], "admitted": _admitted(work, job, adms) if job["gate"] == "gated" else None,
            "gate_state": _gate_state(work, job, adms),
            "last_start": utc_iso(s["last_start"]) if s.get("last_start") else None,
            "last_rc": s.get("last_rc"), "last_duration_sec": s.get("last_duration"),
            "last_success": utc_iso(s["last_success"]) if s.get("last_success") else None,
            "runs": s.get("runs", 0), "failures": s.get("failures", 0),
            "consecutive_failures": s.get("consecutive_failures", 0),
            "breaker_open": bool((s.get("breaker") or {}).get("open")),
            "running_pid": s.get("running_pid"), "held": s.get("held"),
            "next_due": next_due_text(job, s, now) if job["status"] == "active" else None,
            "killed_by_switch": (work / f".bh/config/bh-engine.{job['name']}.disabled").exists(),
            "handover": (hand.get(job["name"]) or {}).get("state", "bh-engine-active"),
        })
    alarm = read_json(work / f".bh/sentinel-state/bh-engine.{host}.alarm.json", None)
    gstate_path = sdir / f"guardian.state.{host}.json"
    try:
        guardian = read_json(gstate_path, None)
    except ValueError:
        guardian = {"unreadable": True}
    return {
        "schema": "bh/engine-sense/v1", "host": host, "at": utc_iso(now),
        "engine": {"alive": alive and age is not None and age < 90, "lock": holder, "heartbeat_age_sec": age,
                   "heartbeat": hb, "paused_all": (work / ".bh/config/bh-engine.disabled").exists()},
        "registry": registry, "alarm": alarm, "jobs": jobs,
        "guardian": {k: (guardian or {}).get(k) for k in ("status", "frozen", "breaker_open", "starts",
                                                           "next_attempt_at", "fail_streak", "last_event",
                                                           "unreadable")},
        "cpu_pressure": dict(zip(("value", "threshold", "source"), cpu_pressure())),
    }


def dashboard_sense(host: str, cron_dir: Path | None = None) -> dict:
    snapshot = sense(host, cron_dir=cron_dir)
    if cron_dir is not None or host != "node-b" or snapshot["engine"]["alive"]:
        return snapshot
    engine = snapshot["engine"]
    holder = engine["lock"]
    heartbeat = engine.get("heartbeat") or {}
    pid = holder.get("pid")
    age = engine["heartbeat_age_sec"]
    if not (holder.get("held") and pid and heartbeat.get("pid") == pid and heartbeat.get("host") == host
            and age is not None and 0 <= age < 90):
        return snapshot
    home = Path.home()
    scheduler = home / ".local/libexec/bh-node-source-scheduler.py"
    argv = proc_cmdline(pid)
    if str(scheduler) not in argv or not is_engine_cmdline(argv, host, scheduler.name):
        return snapshot
    source = home / ".local/share/bh-node-source" / host
    root_value = heartbeat.get("work_root")
    if not isinstance(root_value, str):
        return snapshot
    root = Path(root_value).resolve()
    if root.parent != (source / "code").resolve():
        return snapshot
    fresh = sense(host, work=root, cron_dir=source / "cron.d")
    fresh["engine"]["alive"] = True
    return fresh


def print_sense(d: dict) -> None:
    e = d["engine"]
    print(f"bh-engine {d['host']} @ {d['at']}: {'ALIVE' if e['alive'] else 'DOWN'} "
          f"pid={e['lock'].get('pid')} heartbeat_age={e['heartbeat_age_sec']}s "
          f"registry={'ok' if d['registry']['ok'] else 'COMPILE-FAILED'} "
          f"sha={(d['registry']['sha256'] or d['registry'].get('last_good_sha256') or '-')[:12]}"
          f"{' PAUSED-ALL' if e['paused_all'] else ''}")
    if d["alarm"]:
        print(f"  P0 ALARM {d['alarm']['kind']}: {d['alarm']['detail'][:300]}")
    for err in d["registry"]["errors"][:10]:
        print(f"  compile-error: {err}")
    changed = [j["name"] for j in d["jobs"] if j.get("gate_state") == "ncs-changed" and j["status"] == "active"]
    if changed:
        print(f"  ATTENTION gated by an NCS change since admission ({len(changed)}): {', '.join(changed)}"
              f" -> bh engine admit --changed --host {d['host']} --apply")
    g = d["guardian"]
    print(f"  guardian: status={g.get('status')} frozen={g.get('frozen')} breaker_open={g.get('breaker_open')} "
          f"starts_6h={len(g.get('starts') or [])} fail_streak={g.get('fail_streak')}")
    print(f"  cpu_pressure: {d['cpu_pressure']['source']}={d['cpu_pressure']['value']:.1f} "
          f"(defer above {d['cpu_pressure']['threshold']})")
    print(f"  {'job':44} {'sched':12} {'st':8} {'runs':>5} {'fail':>4} {'rc':>4} {'last_start':20} {'next_due':20} flags")
    for j in d["jobs"]:
        flags = []
        if j["breaker_open"]:
            flags.append("BREAKER")
        if j["held"]:
            flags.append("HELD")
        if j["running_pid"]:
            flags.append(f"running:{j['running_pid']}")
        if j["gate"] == "gated":
            flags.append({"admitted": "admitted", "ncs-changed": "GATED-NCS-CHANGED(re-admit)",
                          "ncs-unreadable": "GATED-NCS-UNREADABLE"}.get(j.get("gate_state"), "GATED-NOT-ADMITTED"))
        if j["killed_by_switch"]:
            flags.append("KILL-SWITCH")
        if j.get("handover", "bh-engine-active") != "bh-engine-active":
            flags.append(f"HANDOVER:{j['handover']}")
        print(f"  {j['name']:44} {str(j['schedule']):12} {j['status']:8} {j['runs']:>5} {j['failures']:>4} "
              f"{str(j['last_rc']):>4} {str(j['last_start']):20} {str(j['next_due']):20} {' '.join(flags)}")


# ---------------------------------------------------------------- CLI
def request(host: str, op: str, job: str, apply: bool, cron_dir: Path | None = None) -> int:
    reg = None
    try:
        reg = bh_cron.compile_registry(WORK, host, cron_dir)
    except bh_cron.CompileError as exc:
        if cron_dir is not None:
            print(str(exc), file=sys.stderr)
            return 2
        reg = read_json(state_dir() / f"last-good-registry.{host}.json", {"jobs": []})
    if job not in {j["name"] for j in bh_cron.jobs_for_host(reg or {"jobs": []}, host)}:
        print(f"bh engine {op}: {job} is not a job on {host}", file=sys.stderr)
        return 2
    if not apply:
        print(f"DRY-RUN bh engine {op} {job} on {host} (add --apply)")
        return 0
    rdir = state_dir() / "requests"
    rdir.mkdir(parents=True, exist_ok=True)
    path = rdir / f"{host}.{time.time():.6f}.{secrets.token_hex(3)}.json"
    atomic_json(path, {"op": op, "job": job, "by": os.environ.get("BH_AGENT") or getpass.getuser(),
                       "at": utc_iso()})
    holder = lock_holder(lock_path(host))
    print(json.dumps({"state": "REQUESTED", "op": op, "job": job, "host": host, "request": str(path),
                      "engine_running": bool(holder.get("held"))}))
    return 0


def admit_changed(host: str, apply: bool, cron_dir: Path | None = None) -> int:
    """Re-admit active gated jobs in the selected registry whose NCS changed."""
    reg = bh_cron.compile_registry(WORK, host, cron_dir)
    adms = read_json(state_dir() / f"admissions.{host}.json", {}) or {}
    names = [j["name"] for j in bh_cron.jobs_for_host(reg, host)
             if j["status"] == "active" and _gate_state(WORK, j, adms) == "ncs-changed"]
    if not names:
        print(json.dumps({"state": "NOTHING-CHANGED", "host": host, "jobs": []}))
        return 0
    if not apply:
        print(json.dumps({"state": "DRY-RUN", "host": host, "would_admit": names}))
        return 0
    rcs = {n: admit(host, n, True, cron_dir) for n in names}
    print(json.dumps({"state": "ADMITTED" if not any(rcs.values()) else "SOME-FAILED", "host": host, "rc": rcs}))
    return 0 if not any(rcs.values()) else 1


def admit(host: str, job_name: str, apply: bool, cron_dir: Path | None = None) -> int:
    reg = bh_cron.compile_registry(WORK, host, cron_dir)
    job = next((j for j in bh_cron.jobs_for_host(reg, host) if j["name"] == job_name), None)
    if not job or job["gate"] != "gated":
        print(f"bh engine admit: {job_name} is not a gated job", file=sys.stderr)
        return 2
    rel = bh_cron.job_ncs(job)
    ncs = WORK / str(rel)
    if not apply:
        print(f"DRY-RUN would run NCS {rel} and admit {job_name} on {host} on pass (add --apply)")
        return 0
    sha = hashlib.sha256(ncs.read_bytes()).hexdigest()
    interp = [sys.executable] if ncs.suffix == ".py" else ["bash"]
    t0 = time.time()
    proc = subprocess.run(interp + [str(ncs)], cwd=str(WORK), capture_output=True, text=True, timeout=1800,
                          env=dict(os.environ, WORK_ROOT=str(WORK)))
    path = state_dir() / f"admissions.{host}.json"
    adms = read_json(path, {}) or {}
    adms[job_name] = {"ncs": rel, "ncs_sha256": sha, "rc": proc.returncode, "admitted_at": utc_iso(),
                      "duration_sec": round(time.time() - t0, 1), "tail": (proc.stdout + proc.stderr)[-1500:]}
    atomic_json(path, adms)
    print(json.dumps({"job": job_name, "admitted": proc.returncode == 0, "ncs": rel, "rc": proc.returncode,
                      "ncs_sha256": sha}, indent=1))
    return 0 if proc.returncode == 0 else 1


def handover_cli(a) -> int:
    by = os.environ.get("BH_AGENT") or getpass.getuser()
    rc, out = handover_mod.handover(WORK, a.job, a.to, a.stage, a.receipt, a.apply, by)
    print(json.dumps(out, indent=1, ensure_ascii=False))
    return rc


def handover_status(as_json: bool) -> int:
    eff = handover_mod.effective(WORK)
    if as_json:
        print(json.dumps({"schema": "bh/job-handover-status/v1", "contract": handover_mod.CONTRACT, "at": utc_iso(),
                          "jobs": eff}, indent=1, ensure_ascii=False))
        return 0
    print(f"{'job':44} {'status':9} {'hosts':16} {'migration':20} sha12        notes")
    for name, e in sorted(eff.items()):
        print(f"{name:44} {str(e['status']):9} {str(e['hosts']):16} {e['state']:20} {e['job_sha256'][:12]} "
              f"{'; '.join(e['reasons'])[:120]}")
    return 0


def job_sha_cli(job: str) -> int:
    raw = handover_mod.raw_jobs(WORK).get(job)
    if raw is None:
        print(f"bh engine job-sha: {job} is not an authored bh-cron.d job", file=sys.stderr)
        return 2
    print(json.dumps({"job": job, "contract": handover_mod.CONTRACT, "job_sha256": handover_mod.job_sha_of(raw),
                      "source": raw.get("_source")}))
    return 0


def guardian_cli(host: str, action: str, apply: bool, from_config: Path | None = None) -> int:
    spec = importlib.util.spec_from_file_location("bh_engine_guardian", HERE / "bh-engine-guardian.py")
    g = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(g)
    return g.cli(action, host, apply, WORK, from_config=from_config)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bh engine", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--host")
    r.add_argument("--once", action="store_true")
    r.add_argument("--tick", type=float, default=1.0)
    r.add_argument("--shadow", action="store_true")
    r.add_argument("--cron-dir", type=Path, help="explicit registry directory used by this engine")
    for name in ("sense", "status", "compile"):
        x = sub.add_parser(name)
        x.add_argument("--host")
        x.add_argument("--json", action="store_true")
        x.add_argument("--cron-dir", type=Path, help="explicit registry directory used by this engine")
    tui = sub.add_parser("tui", help="show live engine health and jobs in the terminal")
    tui.add_argument("--host")
    tui.add_argument("--cron-dir", type=Path, help="explicit registry directory used by this engine")
    tui.add_argument("--once", action="store_true", help="print one snapshot without starting the TUI")
    tui.add_argument("--interval", type=float, default=5.0, help="refresh interval in seconds (default: 5)")
    dashboard_status = sub.add_parser("dashboard-status", help="read the terminal dashboard as JSON")
    dashboard_status.add_argument("--json", action="store_true")
    dashboard_status.add_argument("--host")
    for name in ("trigger", "breaker-reset", "release", "admit"):
        x = sub.add_parser(name)
        if name == "admit":
            x.add_argument("job", nargs="?")
            x.add_argument("--changed", action="store_true",
                           help="re-admit every active gated job whose PAT/NCS changed since admission")
        else:
            x.add_argument("job")
        x.add_argument("--host")
        x.add_argument("--apply", action="store_true")
        x.add_argument("--cron-dir", type=Path, help="explicit registry directory used by this engine")
    hp = sub.add_parser("handover")
    hp.add_argument("job")
    hp.add_argument("--to", required=True)
    hp.add_argument("--stage", choices=("shadow", "disable", "revert"), default="disable")
    hp.add_argument("--receipt")
    hp.add_argument("--apply", action="store_true")
    hs = sub.add_parser("handover-status")
    hs.add_argument("--json", action="store_true")
    js = sub.add_parser("job-sha")
    js.add_argument("job")
    gp = sub.add_parser("guardian")
    gp.add_argument("action", choices=("status", "reset", "install"))
    gp.add_argument("--host")
    gp.add_argument("--apply", action="store_true")
    gp.add_argument("--from-config", type=Path, help="install this trusted exact host config instead of defaults")
    a = p.parse_args(argv)
    if a.cmd == "handover":
        return handover_cli(a)
    if a.cmd == "handover-status":
        return handover_status(a.json)
    if a.cmd == "job-sha":
        return job_sha_cli(a.job)
    host = a.host or default_host()
    if a.cmd == "run":
        return Engine(host, cron_dir=a.cron_dir, shadow=a.shadow).run(once=a.once, tick_sec=a.tick)
    if a.cmd == "dashboard-status":
        from bh_engine_tui_cluster import cluster_snapshot

        dashboard = cluster_snapshot(WORK, host)
        runtime = dashboard_sense(host)
        dashboard["jobs"] = runtime["jobs"]
        print(json.dumps(dashboard, indent=1, ensure_ascii=False))
        return 0
    if a.cmd == "tui":
        if not 1 <= a.interval < float("inf"):
            p.error("tui: --interval must be at least one second and finite")
        import bh_engine_tui
        from bh_engine_tui_cluster import cluster_snapshot

        journal = WORK / f".bh/sentinel-log/bh-engine.{host}.journal.jsonl"
        return bh_engine_tui.run_tui(lambda: dashboard_sense(host, cron_dir=a.cron_dir), journal, a.interval, a.once,
                                     lambda: cluster_snapshot(WORK, host))
    if a.cmd == "compile":
        return bh_cron.main(["--work", str(WORK), "--host", host]
                            + (["--cron-dir", str(a.cron_dir)] if a.cron_dir else [])
                            + (["--json"] if a.json else []))
    if a.cmd in ("sense", "status"):
        d = sense(host, cron_dir=a.cron_dir)
        if a.cmd == "status":
            d = {"host": d["host"], "at": d["at"], "alive": d["engine"]["alive"],
                 "pid": d["engine"]["lock"].get("pid"), "heartbeat_age_sec": d["engine"]["heartbeat_age_sec"],
                 "registry_ok": d["registry"]["ok"], "alarm": (d["alarm"] or {}).get("kind"),
                 "guardian": d["guardian"].get("status"),
                 "gated_ncs_changed": [j["name"] for j in d["jobs"]
                                       if j.get("gate_state") == "ncs-changed" and j["status"] == "active"],
                 "jobs": {j["name"]: {k: j[k] for k in ("last_rc", "last_start", "consecutive_failures",
                                                         "breaker_open", "next_due", "runs")} for j in d["jobs"]}}
            print(json.dumps(d, indent=1, ensure_ascii=False))
        elif a.json:
            print(json.dumps(d, indent=1, ensure_ascii=False))
        else:
            print_sense(d)
        return 0 if d.get("alive", d.get("engine", {}).get("alive")) else 3
    if a.cmd == "admit":
        if a.changed == bool(a.job):
            p.error("admit: give exactly one of <job> or --changed")
        return admit_changed(host, a.apply, a.cron_dir) if a.changed else admit(host, a.job, a.apply, a.cron_dir)
    if a.cmd in ("trigger", "breaker-reset", "release"):
        return request(host, a.cmd, a.job, a.apply, a.cron_dir)
    if a.cmd == "guardian":
        return guardian_cli(host, a.action, a.apply, a.from_config)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
