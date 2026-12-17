#!/usr/bin/env python3
"""bh-engine guardian — the ONLY system-cron line on a host; its one job is keeping bh-engine alive
(canon mem68432: storm-proof, fail-closed, retry interval with backoff; plan §3.3).

Installed as a host-local copy (~/.local/libexec/bh-engine-guardian) so it runs before an NFS Work is
mounted; stdlib only. Cron line (installed by `bh engine guardian install --apply` via `bh crontab-write`):

  * * * * * /usr/bin/flock -n <home>/.local/state/bh/bh-engine/locks/guardian.<host>.lock /usr/bin/timeout 50
            <home>/.local/libexec/bh-engine-guardian --host <host> --config <state>/guardian.<host>.json >> <state>/guardian.cron.<host>.out 2>&1 # bh-engine-guardian

Every runtime path (locks, state, logs, temp) lives under the user's home and is defined ONLY by
runtime_paths() below (IR shared-host-home-only, mem68459); bh-engine.py and vault-replica.py import it.
Names carry the host, so hosts sharing an NFS HOME (node-b/node-x) never share a lock or state file.

One tick:
  0 config file (--config > BH_GUARDIAN_CONFIG > ~/.local/state/bh/bh-engine/guardian.<host>.json if present > legacy
    ~/.config/bh/bh-engine-guardian.<host>.json) must be owned by this uid and not group/world-writable, else precondition
  1 kill switch ~/.config/bh/bh-engine-guardian.disabled -> log once, exit
  2 preconditions (Work mounted/readable, engine entry point, python) -> log, exit; never an attempt
  3 census = engine lock holder + /proc scan + heartbeat
       1 engine, fresh heartbeat      healthy (10 min healthy resets the backoff streak)
       >1 engine / lock held by a non-engine / unreadable state -> FROZEN: start nothing, kill nothing,
                                      Thread alarm to the host Prime, stay frozen until `bh engine guardian reset`
       1 engine, stale heartbeat      hung; after 10 min stale SIGTERM only the verified lock holder (= 1 attempt)
       0 engines                      step 4
  4 backoff 1,2,4,8,16,32,60 min; max 5 starts per rolling 6 h, then breaker_open (alarm, manual reset);
    CPU pressure above threshold defers without counting
  5 start: setsid <python> <engine> run --host H; wait <= 20 s for this pid's fresh heartbeat
  6 JSONL log only on change (guardian.<host>.log, 5 x 5 MB) + Work mirror when present
"""
from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

BACKOFF_MIN = [1, 2, 4, 8, 16, 32, 60]
BUDGET_STARTS = 5
BUDGET_WINDOW = 6 * 3600
HEALTHY_RESET_SEC = 600
HUNG_KILL_SEC = 600
HEARTBEAT_FRESH_SEC = 90
START_WAIT_SEC = 20
STARTING_GRACE_SEC = 60
ALERT_INTERVAL_SEC = 3600
LOG_CAP = 5 * 1024 * 1024
LOG_KEEP = 5
PSI_MAX = 90.0
LOAD_MAX_PER_CPU = 2.0
MARKER = "# bh-engine-guardian"
OVERRIDE_SCHEMA = "bh/engine-guardian-host-override/v1"
OVERRIDE_DIR = ".bh/config/bh-engine-guardian.d"      # tracked, relative to the Work root: <host>.json
OVERRIDE_VALIDATION_KEYS = ("schema", "host")          # checked, never merged into the config
HOST_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def utc(ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def runtime_paths(host: str, home: Path | None = None) -> dict:
    """Single source of truth for every bh-engine runtime path; all under $HOME."""
    home = Path(home or Path.home())
    base = Path(os.environ.get("BH_ENGINE_STATE_DIR") or home / ".local/state/bh/bh-engine")
    locks = base / "locks"
    return {
        "state_dir": base,
        "lock_dir": locks,
        "engine_lock": Path(os.environ.get("BH_ENGINE_LOCK") or locks / f"engine.{host}.lock"),
        "guardian_lock": locks / f"guardian.{host}.lock",
        "replica_lock": Path(os.environ.get("BH_VAULT_REPLICA_LOCK") or locks / f"vault-replica.{host}.lock"),
        "tmp_dir": home / ".cache/bh-engine/tmp" / host,
        "guardian_cron_out": base / f"guardian.cron.{host}.out",
        "kill_switch": home / ".config/bh/bh-engine-guardian.disabled",
        "config_new": base / f"guardian.{host}.json",                       # install target (0600, dir 0700)
        "config_legacy": home / f".config/bh/bh-engine-guardian.{host}.json",  # still honoured at runtime
        "config": Path(os.environ.get("BH_GUARDIAN_CONFIG") or
                       (base / f"guardian.{host}.json" if (base / f"guardian.{host}.json").exists()
                        else home / f".config/bh/bh-engine-guardian.{host}.json")),
        "libexec": home / ".local/libexec/bh-engine-guardian",
    }


def config_path(host: str) -> Path:
    """Runtime resolution (the --config arg is applied by main()): BH_GUARDIAN_CONFIG env > new path if it
    exists > legacy path."""
    return runtime_paths(host)["config"]


def install_config_path(host: str) -> Path:
    """Where `guardian install` writes: BH_GUARDIAN_CONFIG env when set, else the new state-dir path."""
    rp = runtime_paths(host)
    return Path(os.environ["BH_GUARDIAN_CONFIG"]) if os.environ.get("BH_GUARDIAN_CONFIG") else rp["config_new"]


class OverrideError(Exception):
    pass


def apply_host_override(cfg: dict, work: Path, host: str) -> dict:
    """Merge the tracked <work>/.bh/config/bh-engine-guardian.d/<host>.json into a default_config() dict.
    Top-level keys override (only keys default_config produces); `env` merges key-by-key, null removes a key;
    `schema`/`host` are validation only. No file for the host -> cfg returned unchanged."""
    if not HOST_RE.fullmatch(host):
        return cfg
    path = Path(work) / OVERRIDE_DIR / f"{host}.json"
    if not path.is_file():
        return cfg
    try:
        ov = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OverrideError(f"{path}: unreadable or invalid JSON ({exc})")
    if not isinstance(ov, dict):
        raise OverrideError(f"{path}: top level must be a JSON object")
    if ov.get("schema") != OVERRIDE_SCHEMA:
        raise OverrideError(f"{path}: schema {ov.get('schema')!r} != {OVERRIDE_SCHEMA!r}")
    if ov.get("host") != host:
        raise OverrideError(f"{path}: host {ov.get('host')!r} != --host {host!r}")
    out = dict(cfg)
    out["env"] = dict(cfg.get("env") or {})
    for key, val in ov.items():
        if key in OVERRIDE_VALIDATION_KEYS:
            continue
        if key not in cfg:
            raise OverrideError(f"{path}: unknown key {key!r} (allowed: {sorted(set(cfg) - set(OVERRIDE_VALIDATION_KEYS))})")
        if key != "env":
            out[key] = val
            continue
        if not isinstance(val, dict):
            raise OverrideError(f"{path}: env must be an object")
        for ek, ev in val.items():
            if ev is None:
                out["env"].pop(ek, None)
            elif isinstance(ev, str):
                out["env"][ek] = ev
            else:
                raise OverrideError(f"{path}: env.{ek} must be a string or null")
    return out


def config_file_problem(path: Path) -> str | None:
    """Config-file trust check before a tick: owned by this uid and not group/world-writable."""
    try:
        st = os.stat(path)
    except OSError as exc:
        return f"config:{path}:{exc}"
    if st.st_uid != os.getuid():
        return f"config-owner:{path}:uid={st.st_uid}!={os.getuid()}"
    if st.st_mode & 0o022:
        return f"config-mode:{path}:{oct(st.st_mode & 0o7777)} is group/world-writable"
    return None


def default_config(host: str, work: Path) -> dict:
    home = Path.home()
    user = getpass.getuser()
    uid = os.getuid()
    rp = runtime_paths(host, home)
    return {
        "schema": "bh/engine-guardian-config/v1",
        "host": host,
        "work_root": str(work),
        "engine": str(work / ".bh/scripts/bh-engine/bh-engine.py"),
        "engine_marker": "bh-engine.py",
        "python": "/usr/bin/python3",
        "mount_check": None,                       # e.g. /share/node-x on node-b/node-x (NFS Work)
        "work_sentinel": str(work / ".bh/config/agent-slots.yaml"),
        "state_dir": str(rp["state_dir"]),
        "engine_lock": str(rp["engine_lock"]),
        "guardian_lock": str(rp["guardian_lock"]),
        "kill_switch": str(rp["kill_switch"]),
        "bh": str(home / ".local/bin/bh"),
        "prime_seat": "raven",
        "env": {"PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "HOME": str(home), "USER": user,
                "LANG": "C.UTF-8", "WORK_ROOT": str(work), "XDG_RUNTIME_DIR": f"/run/user/{uid}",
                "TMPDIR": str(rp["tmp_dir"]),
                "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus"},
    }


class Guardian:
    def __init__(self, cfg: dict, now: float | None = None):
        self.cfg = cfg
        self.host = cfg["host"]
        self.now = time.time() if now is None else now
        self.sdir = Path(cfg["state_dir"])
        self.state_file = self.sdir / f"guardian.state.{self.host}.json"
        self.log_file = self.sdir / f"guardian.{self.host}.log"
        self.alarm_file = self.sdir / f"guardian.alarm.{self.host}.json"
        self.hb_file = self.sdir / f"heartbeat.{self.host}.json"
        self.engine_out = self.sdir / f"engine.{self.host}.out"
        self.mirror = Path(cfg["work_root"]) / f".bh/sentinel-log/bh-engine-guardian.{self.host}.jsonl"
        self.meta_file = self.sdir / f"guardian.meta.{self.host}.json"
        self.state: dict = {}
        try:  # non-control bookkeeping (log de-dupe, alert rate limit); losing it costs one extra line/alert
            self.meta = json.loads(self.meta_file.read_text())
            assert isinstance(self.meta, dict)
        except (OSError, ValueError, AssertionError):
            self.meta = {}

    # ----- io -----
    def rotate(self, path: Path) -> None:
        try:
            if path.stat().st_size < LOG_CAP:
                return
        except FileNotFoundError:
            return
        for i in range(LOG_KEEP - 1, 0, -1):
            older = path.with_name(f"{path.name}.{i}")
            if i == LOG_KEEP - 1:
                older.unlink(missing_ok=True)
            prev = path.with_name(f"{path.name}.{i - 1}") if i > 1 else path
            if prev.exists():
                os.replace(prev, older)

    def log(self, event: str, **fields) -> None:
        """One JSONL line per *change*: repeated identical events are suppressed."""
        sig = json.dumps([event, fields.get("reason")], sort_keys=True)
        if self.meta.get("last_event_sig") == sig and not fields.get("force"):
            return
        fields.pop("force", None)
        self.meta["last_event_sig"] = sig
        self.state["last_event"] = {"ts": utc(self.now), "event": event, **fields}
        line = json.dumps({"ts": utc(self.now), "host": self.host, "event": event, **fields}, sort_keys=True)
        self.sdir.mkdir(parents=True, exist_ok=True)
        self.rotate(self.log_file)
        with self.log_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        try:
            if self.mirror.parent.is_dir():
                self.rotate(self.mirror)
                with self.mirror.open("a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
        except OSError:
            pass

    def save(self) -> None:
        tmp = self.state_file.with_name(f".{self.state_file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.state, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, self.state_file)
        self.save_meta()

    def save_meta(self) -> None:
        tmp = self.meta_file.with_name(f".{self.meta_file.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.meta, indent=1, sort_keys=True) + "\n")
        os.replace(tmp, self.meta_file)

    def load_state(self) -> bool:
        """False = state exists but is unreadable/contradictory (fail-closed)."""
        if not self.state_file.exists():
            self.state = {"status": "init", "starts": [], "fail_streak": 0, "next_attempt_at": 0,
                          "frozen": None, "breaker_open": False}
            return True
        try:
            st = json.loads(self.state_file.read_text())
            assert isinstance(st, dict) and isinstance(st.get("starts", []), list)
            assert isinstance(st.get("fail_streak", 0), int) and st.get("fail_streak", 0) >= 0
            self.state = st
            return True
        except (OSError, ValueError, AssertionError):
            return False

    def alert(self, kind: str, detail: str) -> None:
        """Thread alarm to the host Prime, rate-limited; the alarm file is always written."""
        body = {"ts": utc(self.now), "host": self.host, "kind": kind, "detail": detail}
        try:
            self.sdir.mkdir(parents=True, exist_ok=True)
            self.alarm_file.write_text(json.dumps(body, indent=1) + "\n")
        except OSError:
            pass
        alerts = self.meta.setdefault("alerts", {})
        if self.now - alerts.get(kind, 0) < ALERT_INTERVAL_SEC:
            return
        alerts[kind] = self.now
        bh = self.cfg.get("bh")
        if not bh or not Path(bh).exists():
            self.log("alert-undelivered", kind=kind, reason="bh-missing")
            return
        ndir = self.sdir / "notices"
        ndir.mkdir(parents=True, exist_ok=True)
        bf = ndir / f"guardian.{self.host}.{int(self.now)}.{secrets.token_hex(3)}.md"
        bf.write_text(f"# bh-engine guardian {kind} on {self.host}\n\n{detail}\n\n"
                      f"State: `{self.state_file}`. Inspect with `bh engine sense --host {self.host}`; "
                      f"after resolving: `bh engine guardian reset --host {self.host} --apply`.\n", encoding="utf-8")
        seat = str(self.cfg.get("prime_seat", "raven")).capitalize()
        argv = [bh, "thread-notice", "--kind", "Agent", "--recipient", seat, "--sender", seat,
                "--request-id", f"bh-engine-guardian-{self.host}-{int(self.now)}", "--topic", "bh-engine-guardian",
                "--notice-kind", "NOTICE", "--body-file", str(bf)]
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=25, env=self.env(),
                               cwd=self.cfg["work_root"])
            self.log("alert-sent", kind=kind, rc=p.returncode, detail=(p.stdout + p.stderr)[-300:], force=True)
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.log("alert-undelivered", kind=kind, reason=str(exc)[:200], force=True)

    def env(self) -> dict:
        env = {k: v for k, v in os.environ.items()}
        env.update(self.cfg.get("env") or {})
        return env

    # ----- census -----
    def engines(self) -> list[int]:
        me = os.getuid()
        marker = self.cfg.get("engine_marker", "bh-engine.py")
        found = []
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                if d.stat().st_uid != me:
                    continue
                argv = [a.decode(errors="replace") for a in (d / "cmdline").read_bytes().split(b"\0") if a]
            except OSError:
                continue
            if self.is_engine(argv, marker):
                found.append(int(d.name))
        return sorted(found)

    def is_engine(self, argv: list[str], marker: str) -> bool:
        """Count the engine's own run invocation, not an argv payload or wrapper."""
        if not argv or not marker:
            return False
        # Guardian starts [python, engine, run, --host, host]. Permit a direct
        # entry point or CPython flags before the script, never -c/-m payloads.
        i = 0
        executable = Path(argv[0]).name
        if argv[0] == self.cfg.get("python") or re.fullmatch(r"(?:python|pypy)(?:[0-9]+(?:\.[0-9]+)?)?[dt]?", executable):
            i = 1
            while i < len(argv) and argv[i].startswith("-"):
                opt = argv[i]
                if opt == "--":
                    i += 1
                    break
                if opt in ("-X", "-W", "--check-hash-based-pycs"):
                    i += 2
                elif opt.startswith(("-X", "-W")) or re.fullmatch(r"-[bBdEiIOPqRsSuvx]+", opt):
                    i += 1
                else:
                    return False
        if i + 1 >= len(argv):
            return False
        script = argv[i]
        if script != self.cfg.get("engine") and script != marker and Path(script).name != marker:
            return False
        if argv[i + 1] != "run":
            return False
        args = argv[i + 2:]
        # Conservative for repeated flags: preserve a possible local invocation.
        return any(a == "--host=" + self.host or
                   (a == "--host" and args[n + 1:n + 2] == [self.host])
                   for n, a in enumerate(args))

    def lock_holder(self) -> tuple[bool | None, int | None]:
        lock = Path(self.cfg["engine_lock"])
        if not lock.exists():
            return False, None
        try:
            fh = open(lock, "a+")
        except OSError:
            return None, None
        try:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
                return False, None
            except OSError:
                fh.seek(0)
                try:
                    return True, int(json.loads(fh.read() or "{}").get("pid"))
                except (ValueError, TypeError):
                    return True, None
        finally:
            fh.close()

    def heartbeat(self) -> dict | None:
        try:
            return json.loads(self.hb_file.read_text())
        except (OSError, ValueError):
            return None

    @staticmethod
    def proc_age(pid: int) -> float:
        try:
            ticks = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            uptime = float(Path("/proc/uptime").read_text().split()[0])
            return uptime - ticks / os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, IndexError):
            return 0.0

    def pressure(self) -> tuple[float, float, str]:
        try:
            for line in Path("/proc/pressure/cpu").read_text().splitlines():
                if line.startswith("some "):
                    f = dict(kv.split("=") for kv in line.split()[1:])
                    return float(f["avg60"]), float(self.cfg.get("psi_max", PSI_MAX)), "psi-cpu-some-avg60"
        except (OSError, KeyError, ValueError):
            pass
        return (os.getloadavg()[0] / (os.cpu_count() or 1), float(self.cfg.get("load_max_per_cpu", LOAD_MAX_PER_CPU)),
                "loadavg-per-cpu")

    # ----- the tick -----
    def freeze(self, reason: str, detail: str) -> int:
        if not self.state.get("frozen"):
            self.state["frozen"] = {"reason": reason, "at": utc(self.now), "detail": detail}
        self.state["status"] = "frozen"
        self.log("frozen", reason=reason, detail=detail)
        self.alert("frozen", f"Guardian FROZEN ({reason}): {detail}. It starts nothing and kills nothing "
                             f"until a manual reset.")
        self.save()
        return 4

    def preconditions(self) -> str | None:
        mc = self.cfg.get("mount_check")
        if mc and not os.path.ismount(mc):
            return f"mount:{mc}"
        for key in ("work_sentinel", "engine"):
            p = Path(self.cfg[key])
            try:
                if not p.is_file() or not os.access(p, os.R_OK):
                    return f"{key}:{p}"
            except OSError:
                return f"{key}:{p}"
        if not Path(self.cfg["python"]).exists():
            return f"python:{self.cfg['python']}"
        return None

    def tick(self) -> int:
        ks = Path(self.cfg["kill_switch"])
        self.sdir.mkdir(parents=True, exist_ok=True)
        if not self.load_state():
            self.state = {}
            self.log("frozen", reason="state-unreadable", detail=str(self.state_file))
            self.alert("frozen", f"guardian state {self.state_file} is unreadable or contradictory; left untouched "
                                 f"for inspection (fail-closed)")
            self.save_meta()                        # the unreadable state file itself is left untouched
            return 4
        self.state["starts"] = [t for t in self.state.get("starts", []) if self.now - t < BUDGET_WINDOW]
        if ks.exists():
            self.log("kill-switch", reason=str(ks))
            self.save()
            return 0
        pre = self.preconditions()
        if pre:
            self.state["status"] = "precondition"
            self.log("precondition", reason=pre)
            self.save()
            return 0
        if self.state.get("frozen"):
            self.log("frozen", reason=self.state["frozen"]["reason"], detail="awaiting manual reset")
            self.save()
            return 4
        if self.state.get("breaker_open"):
            self.state["status"] = "breaker_open"
            self.log("breaker-open", reason="start budget exhausted; awaiting manual reset")
            self.save()
            return 5

        pids = self.engines()
        held, holder = self.lock_holder()
        hb = self.heartbeat()
        if held is None:
            return self.freeze("lock-unreadable", f"engine lock {self.cfg['engine_lock']} cannot be opened")
        if len(pids) > 1:
            return self.freeze("multiple-engines", f"{len(pids)} engine processes: {pids}")
        if held and (holder is None or holder not in pids):
            return self.freeze("lock-held-by-non-engine", f"lock holder pid={holder}, engine pids={pids}")
        if len(pids) == 1:
            pid = pids[0]
            if not held:
                if self.proc_age(pid) < STARTING_GRACE_SEC:
                    self.state["status"] = "starting"
                    self.log("starting", pid=pid)
                    self.save()
                    return 0
                return self.freeze("engine-without-lock", f"engine pid={pid} runs without holding the lock")
            # heartbeat age is a wall-clock fact (self.now only drives backoff/budget bookkeeping)
            fresh = bool(hb and hb.get("pid") == pid and time.time() - float(hb.get("epoch", 0)) < HEARTBEAT_FRESH_SEC)
            if fresh:
                self.state.pop("hung_since", None)
                since = self.state.setdefault("healthy_since", self.now)
                if self.now - since >= HEALTHY_RESET_SEC and self.state.get("fail_streak"):
                    self.state["fail_streak"] = 0
                    self.state["next_attempt_at"] = 0
                    self.log("healthy-reset", pid=pid)
                self.state["status"] = "healthy"
                self.state["engine_pid"] = pid
                self.log("healthy", pid=pid)
                self.save()
                return 0
            if self.proc_age(pid) < STARTING_GRACE_SEC:
                self.state["status"] = "starting"
                self.save()
                return 0
            self.state.pop("healthy_since", None)
            hung = self.state.setdefault("hung_since", self.now)
            self.state["status"] = "hung"
            if self.now - hung < HUNG_KILL_SEC:
                self.log("hung", pid=pid, reason="stale heartbeat")
                self.save()
                return 0
            if not self.budget_allows():
                return self.open_breaker()
            try:
                os.kill(pid, signal.SIGTERM)          # only the verified lock holder, never anything else
            except OSError as exc:
                self.log("hung-kill-failed", pid=pid, reason=str(exc))
            self.state["starts"].append(self.now)
            self.bump_backoff()
            self.state.pop("hung_since", None)
            self.log("hung-terminated", pid=pid, reason="heartbeat stale > 10 min", force=True)
            self.save()
            return 0
        # zero engines
        self.state.pop("healthy_since", None)
        self.state.pop("hung_since", None)
        if self.now < float(self.state.get("next_attempt_at", 0)):
            self.state["status"] = "backoff"
            self.log("backoff", reason=f"next attempt {utc(self.state['next_attempt_at'])}")
            self.save()
            return 0
        if not self.budget_allows():
            return self.open_breaker()
        val, lim, src = self.pressure()
        if val > lim:
            self.state["status"] = "deferred"
            self.log("deferred", reason=f"{src}={val:.1f}>{lim}")
            self.save()
            return 0
        return self.start()

    def budget_allows(self) -> bool:
        return len(self.state["starts"]) < BUDGET_STARTS

    def open_breaker(self) -> int:
        self.state["breaker_open"] = True
        self.state["status"] = "breaker_open"
        self.log("breaker-open", reason=f"{len(self.state['starts'])} starts within 6h", force=True)
        self.alert("breaker-open", f"bh-engine needed {len(self.state['starts'])} starts within 6 h on {self.host}; "
                                   f"guardian stopped trying. Engine output: {self.engine_out}")
        self.save()
        return 5

    def bump_backoff(self) -> None:
        streak = int(self.state.get("fail_streak", 0))
        self.state["next_attempt_at"] = self.now + 60 * BACKOFF_MIN[min(streak, len(BACKOFF_MIN) - 1)]
        self.state["fail_streak"] = streak + 1

    def start(self) -> int:
        self.state["starts"].append(self.now)
        self.bump_backoff()           # every start advances the streak; 10 min of health resets it
        self.rotate(self.engine_out)
        tmpdir = (self.cfg.get("env") or {}).get("TMPDIR")
        if tmpdir:
            Path(tmpdir).mkdir(parents=True, exist_ok=True)
        argv = [self.cfg["python"], self.cfg["engine"], "run", "--host", self.host]
        with self.engine_out.open("ab") as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=out, cwd=self.cfg["work_root"],
                                    env=self.env(), start_new_session=True, close_fds=True)
        deadline = time.monotonic() + float(self.cfg.get("start_wait_sec", START_WAIT_SEC))
        ok = False
        while time.monotonic() < deadline:
            hb = self.heartbeat()
            if hb and hb.get("pid") == proc.pid and time.time() - float(hb.get("epoch", 0)) < HEARTBEAT_FRESH_SEC:
                ok = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.5)
        if ok:
            self.state["status"] = "started"
            self.state["engine_pid"] = proc.pid
            self.log("started", pid=proc.pid, force=True)
        else:
            rc = proc.poll()
            try:
                tail = self.engine_out.read_bytes()[-600:].decode(errors="replace")
            except OSError:
                tail = ""
            self.state["status"] = "start-failed"
            self.log("start-failed", pid=proc.pid, rc=rc, tail=tail, force=True)
        self.save()
        return 0 if ok else 6

    def reset(self) -> dict:
        old = None
        if self.state_file.exists():
            old = self.state_file.with_name(f"{self.state_file.name}.reset-{int(self.now)}")
            shutil.copy2(self.state_file, old)
        self.state = {"status": "reset", "starts": [], "fail_streak": 0, "next_attempt_at": 0, "frozen": None,
                      "breaker_open": False, "reset_at": utc(self.now)}
        self.alarm_file.unlink(missing_ok=True)
        self.log("reset", reason="manual", force=True)
        self.save()
        return {"state": "RESET", "backup": str(old) if old else None, "state_file": str(self.state_file)}


def cron_line(cfg: dict, libexec: Path, config: Path | None = None) -> str:
    rp = runtime_paths(cfg["host"])
    out = Path(cfg["state_dir"]) / f"guardian.cron.{cfg['host']}.out"
    lock = cfg.get("guardian_lock") or str(rp["guardian_lock"])
    config = config or install_config_path(cfg["host"])
    return (f"* * * * * /usr/bin/flock -n {lock} /usr/bin/timeout 50 "
            f"{libexec} --host {cfg['host']} --config {config} >> {out} 2>&1 {MARKER}")


def cli(action: str, host: str, apply: bool, work: Path, from_config: Path | None = None) -> int:
    """`bh engine guardian status|reset|install` (called from bh-engine.py)."""
    cpath = config_path(host)
    if from_config is not None and action != "install":
        print("guardian --from-config requires install", file=sys.stderr)
        return 2
    if action == "install":
        cpath = install_config_path(host)
        try:
            if from_config is None:
                cfg = apply_host_override(default_config(host, work), work, host)
            else:
                problem = config_file_problem(from_config)
                if problem:
                    raise OverrideError(problem)
                cfg = json.loads(from_config.read_text(encoding="utf-8"))
                if (not isinstance(cfg, dict)
                        or cfg.get("schema") != "bh/engine-guardian-config/v1"
                        or cfg.get("host") != host
                        or set(cfg) != set(default_config(host, work))
                        or not isinstance(cfg.get("env"), dict)
                        or any(not isinstance(k, str) or not isinstance(v, str)
                               for k, v in cfg["env"].items())):
                    raise OverrideError("exact config schema, host, fields or environment mismatch")
        except (OverrideError, OSError, ValueError) as exc:
            print(f"guardian install refused: config invalid: {exc}", file=sys.stderr)
            return 2
    else:
        cfg = json.loads(cpath.read_text()) if cpath.exists() else default_config(host, work)
    g = Guardian(cfg)
    if action == "status":
        ok = g.load_state()
        print(json.dumps({"config": str(cpath), "config_installed": cpath.exists(), "state_readable": ok,
                          "state": g.state if ok else None,
                          "alarm": json.loads(g.alarm_file.read_text()) if g.alarm_file.exists() else None,
                          "crontab_line": cron_line(cfg, runtime_paths(host)["libexec"], install_config_path(host))},
                         indent=1))
        return 0
    if action == "reset":
        if not apply:
            print(f"DRY-RUN would back up and reset {g.state_file} (clears frozen/breaker/backoff); add --apply")
            return 0
        print(json.dumps(g.reset()))
        return 0
    # install: host-local guardian copy + config + exactly one BH crontab line via `bh crontab-write`
    libexec = runtime_paths(host)["libexec"]
    line = cron_line(cfg, libexec, cpath)
    current = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    lines = [l for l in (current.stdout.splitlines() if current.returncode == 0 else []) if MARKER not in l]
    new = "\n".join(lines + [line]) + "\n"
    if not apply:
        print(json.dumps({"state": "DRY-RUN", "install_copy": str(libexec), "config": str(cpath), "config_body": cfg,
                          "crontab_after": new}, indent=1))
        return 0
    libexec.parent.mkdir(parents=True, exist_ok=True)
    Path(cfg["state_dir"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    for d in (Path(cfg["state_dir"]) / "locks", Path((cfg.get("env") or {}).get("TMPDIR") or runtime_paths(host)["tmp_dir"])):
        d.mkdir(parents=True, exist_ok=True)
    tmp = libexec.with_name(libexec.name + ".tmp")
    shutil.copy2(Path(__file__).resolve(), tmp)
    os.chmod(tmp, 0o755)
    os.replace(tmp, libexec)
    cpath.parent.mkdir(mode=0o700, parents=True, exist_ok=True)   # created 0700 (an existing dir is left as is)
    ctmp = cpath.with_name(f".{cpath.name}.{os.getpid()}.tmp")
    fd = os.open(ctmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(cfg, indent=1) + "\n")
    os.chmod(ctmp, 0o600)
    os.replace(ctmp, cpath)
    Path(cfg["state_dir"]).mkdir(parents=True, exist_ok=True)
    p = subprocess.run([cfg["bh"], "crontab-write", "-"], input=new, capture_output=True, text=True,
                       env=dict(os.environ, WORK_ROOT=str(work)))
    print(json.dumps({"state": "INSTALLED" if p.returncode == 0 else "CRONTAB_WRITE_FAILED", "install_copy": str(libexec),
                      "config": str(cpath), "crontab_line": line, "crontab_write": (p.stdout + p.stderr).strip()},
                     indent=1))
    return p.returncode


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", required=True)
    ap.add_argument("--config")
    a = ap.parse_args(argv)
    cpath = Path(a.config) if a.config else config_path(a.host)   # --config > env > new path if present > legacy
    bad = config_file_problem(cpath) if cpath.exists() else None
    if bad:  # fail closed for this check only: never run the engine off an untrusted config file
        print(json.dumps({"ts": utc(), "host": a.host, "event": "precondition", "reason": bad}))
        return 0
    try:
        cfg = json.loads(cpath.read_text())
        assert cfg.get("host") == a.host
    except (OSError, ValueError, AssertionError) as exc:
        # No config -> nothing to guard with; do not guess paths. Printed to the cron .out file.
        print(json.dumps({"ts": utc(), "host": a.host, "event": "precondition", "reason": f"config:{cpath}:{exc}"}))
        return 0
    try:
        return Guardian(cfg).tick()
    except Exception as exc:  # the cron line must never crash-loop silently
        print(json.dumps({"ts": utc(), "host": a.host, "event": "guardian-error", "error": repr(exc)[:500]}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
