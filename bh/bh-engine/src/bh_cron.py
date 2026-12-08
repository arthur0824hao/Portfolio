#!/usr/bin/env python3
"""bh.cron job format: loader, compiler and lint (canon mem68432, plan §3.2).

Job definitions are git-tracked YAML under `.bh/config/bh-cron.d/*.yaml`. Each file is either a
list of job mappings or a mapping with a `jobs:` list. The engine compiles every file into one
registry; a registry that does not compile as a whole is never run in part (the engine keeps the
last-good compiled registry instead, see bh-engine.py).

Job fields (unknown keys are compile errors, so a typo cannot silently change behaviour):

  name        bh.cron.<slug>                      unique across all files
  owner       registered seat (agent-slots.yaml)  failure notices go to this seat's Thread
  hosts       [host, ...] | all                   slot hosts (agent-slots runtime_host + cluster aliases)
  kind        job | resident                      resident = supervised long-running process
  schedule    {cron: "M H DOM MON DOW"} (UTC) | {every: "5s|30s|2m|6h"}   (job only)
  exec        {script: <repo-relative or absolute>, args: [...], interpreter: str|[argv],
               stdout: <append path>}
              $WORK, $HOME and $HOST expand inside script/args/interpreter/stdout.
  timeout_sec int, default 60                     (job only)
  concurrency skip                                a job whose previous run is alive is skipped
  catch_up    once | none                         cron only: fire a missed slot once, or only on time
  gate        allowed | gated                     gated jobs run only after `bh engine admit <job>`
  ncs         repo-relative NCS path              required when gated (legacy key `pat` is read as an
                                                  alias; NCS = Nerve Conduction Study, ex-PAT)
  effect      free text (effect_surface vocabulary)
  max_consecutive_failures  int, default 5        breaker opens after this many failed runs
  breaker_cooldown_sec      int, default 0        0 = breaker stays open until `bh engine breaker-reset`
  storm_policy normal | critical                  critical ignores the host CPU-pressure deferral
  restart     {backoff_sec: [..], max_restarts: N, window_sec: S, hold_exit_codes: [..]}  (resident only)
  activation  always | demand                     resident only (default always). demand = on-demand resident:
                                                  started on a wake request or open connections, stopped after
                                                  idle_stop_sec at zero connections (journal resident-wake /
                                                  resident-sleep); see bh-engine.py demand_*().
  idle_stop_sec int, default 300                  demand only
  demand      {file: <path>, stale_sec: 60, state_file: <path>}   demand only. file = bh/engine-demand/v1
              JSON written by the demand sources (wake_at + per-source connections); a source whose
              written_at is older than stale_sec counts as zero connections from written_at. state_file
              (default <dir of file>/engine-state.json) is where the engine publishes SLEEPING/RUNNING/BUSY/...
  notify      {thread: <seat>}                    default: owner
  status      active | disabled | retired
  note        free text
"""
from __future__ import annotations

import hashlib
from functools import lru_cache
import importlib.util
import json
import os
import re
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SCHEMA = "bh/cron-registry/v1"
NAME_RE = re.compile(r"bh\.cron\.[a-z0-9][a-z0-9.-]{0,95}\Z")
EVERY_RE = re.compile(r"(\d+)(s|m|h)\Z")
ALLOWED_KEYS = {
    "name", "owner", "hosts", "kind", "schedule", "exec", "timeout_sec", "concurrency", "catch_up",
    "gate", "ncs", "pat", "effect", "max_consecutive_failures", "breaker_cooldown_sec", "storm_policy",
    "restart", "notify", "status", "note", "activation", "idle_stop_sec", "demand",
}
DEMAND_KEYS = {"file", "stale_sec", "state_file"}
EXEC_KEYS = {"script", "args", "interpreter", "stdout"}
RESTART_KEYS = {"backoff_sec", "max_restarts", "window_sec", "hold_exit_codes"}
CRON_BOUNDS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]


class CompileError(Exception):
    """The registry as a whole does not compile; `errors` lists every problem found."""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]) + (f" (+{len(errors) - 5} more)" if len(errors) > 5 else ""))
        self.errors = errors


def job_ncs(job: dict) -> str | None:
    """The job's NCS path. Compiled registries written before the PAT -> NCS metabolism carry `pat`."""
    return job.get("ncs") or job.get("pat")


def _dispatcher():
    """Reuse the proven cron_due catch-up matcher of the legacy dispatcher (plan §3.1)."""
    path = HERE.parent / "core/bh-cns-cron-dispatcher.py"
    spec = importlib.util.spec_from_file_location("bh_cns_cron_dispatcher", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


_DISPATCHER = None


def cron_due(expr: str, now_ts: float, last_ts: float) -> bool:
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = _dispatcher()
    return bool(_DISPATCHER.cron_due(expr, now_ts, last_ts))


def cron_matches_minute(expr: str, ts: float) -> bool:
    """catch_up: none -> the job fires only in its own scheduled minute."""
    global _DISPATCHER
    if _DISPATCHER is None:
        _DISPATCHER = _dispatcher()
    import time as _t
    return bool(_DISPATCHER._matches_cron(expr.split(), _t.gmtime(int(ts) - int(ts) % 60)))


def validate_cron(expr: str) -> str | None:
    """Accept only the syntax the matcher implements: *, */N, A, A-B and comma lists."""
    parts = str(expr).split()
    if len(parts) != 5:
        return "cron expression needs 5 fields"
    for field, (lo, hi) in zip(parts, CRON_BOUNDS):
        for part in field.split(","):
            if part == "*":
                continue
            if part.startswith("*/"):
                if not part[2:].isdigit() or int(part[2:]) < 1:
                    return f"bad step {part!r}"
                continue
            bounds = part.split("-", 1)
            if not all(b.isdigit() for b in bounds):
                return f"bad field {part!r}"
            nums = [int(b) for b in bounds]
            if any(n < lo or n > hi for n in nums) or (len(nums) == 2 and nums[0] > nums[1]):
                return f"field {part!r} outside {lo}-{hi}"
    return None


def every_seconds(text: str) -> int | None:
    m = EVERY_RE.fullmatch(str(text).strip())
    if not m:
        return None
    n = int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)]
    return n if n >= 1 else None


def expand(value: str, work: Path, host: str) -> str:
    return (str(value).replace("$WORK_ROOT", str(work)).replace("$WORK", str(work))
            .replace("$HOME", str(Path.home())).replace("$HOST", host))


def known_hosts(work: Path) -> set[str]:
    hosts: set[str] = set()
    slots = yaml.safe_load((work / ".bh/config/agent-slots.yaml").read_text(encoding="utf-8")) or {}
    for group in ("slots", "fleet_slots"):
        for slot in (slots.get(group) or {}).values():
            if isinstance(slot, dict) and slot.get("runtime_host"):
                hosts.add(str(slot["runtime_host"]))
    clusters_path = work / ".bh/config/bh-engine-clusters.yaml"
    if clusters_path.exists():
        clusters = yaml.safe_load(clusters_path.read_text(encoding="utf-8")) or {}
        for entry in (clusters.get("clusters") or {}).values():
            hosts.update(str(h) for h in (entry.get("host_aliases") or []))
    # node-x shares node-b's NFS Work tree (plan §2) and runs its own host-scoped engine.
    hosts.add("node-x")
    return hosts


def registered_seats(work: Path) -> set[str]:
    slots = yaml.safe_load((work / ".bh/config/agent-slots.yaml").read_text(encoding="utf-8")) or {}
    return {str(s.get("current", "")).lower() for s in (slots.get("slots") or {}).values() if s.get("current")}


def source_files(work: Path, cron_dir: Path | None = None) -> list[Path]:
    d = cron_dir or (work / ".bh/config/bh-cron.d")
    return sorted(p for p in d.glob("*.yaml") if p.is_file())


@lru_cache(maxsize=128)
def _compile_dependencies(raw: bytes, work: Path, host: str | None) -> tuple[Path, ...]:
    """Cache declared paths, never their availability or an authorization result."""
    try:
        jobs = yaml.safe_load(raw)
    except (UnicodeError, yaml.YAMLError):
        return ()
    if isinstance(jobs, dict):
        jobs = jobs.get("jobs")
    if not isinstance(jobs, list):
        return ()
    paths: set[Path] = set()
    for job in jobs:
        if not isinstance(job, dict):
            continue
        ex = job.get("exec")
        script = ex.get("script") if isinstance(ex, dict) else None
        if job.get("status", "active") == "active" and isinstance(script, str):
            if script.startswith(("/", "$")):
                hs = job.get("hosts")
                if host is not None and (hs == "all" or isinstance(hs, list)
                                         and ("all" in hs or host in hs)):
                    paths.add(Path(expand(script, work, host)))
            else:
                paths.add(work / script)
        if job.get("gate", "allowed") == "gated":
            ncs = job.get("ncs")
            if ncs is None:
                ncs = job.get("pat")
            if isinstance(ncs, str):
                paths.add(work / ncs)
    return tuple(sorted(paths))


def sources_fingerprint(files: list[Path], work: Path, host: str | None = None) -> str:
    """Identity of compile inputs, including dependencies restored without a YAML edit."""
    h = hashlib.sha256((SCHEMA + ":compile-inputs/v2\0" + str(work) + "\0"
                        + str(host) + "\0").encode())
    dependencies: set[Path] = set()
    for p in files:
        raw = p.read_bytes()
        h.update(p.name.encode() + b"\0" + raw + b"\0")
        dependencies.update(_compile_dependencies(raw, work, host))
    for relative in (".bh/config/agent-slots.yaml", ".bh/config/bh-engine-clusters.yaml"):
        p = work / relative
        try:
            raw = p.read_bytes()
        except OSError as exc:
            raw = f"UNREADABLE:{exc.errno}".encode()
        h.update(relative.encode() + b"\0" + raw + b"\0")
    for p in sorted(dependencies):
        h.update(str(p).encode() + b"\0" + (b"file" if p.is_file() else b"missing") + b"\0")
    return h.hexdigest()


def _job(raw: dict, where: str, work: Path, hosts: set[str], seats: set[str], host: str | None,
         errors: list[str]) -> dict | None:
    def err(msg: str) -> None:
        errors.append(f"{where}: {msg}")

    if not isinstance(raw, dict):
        err("job must be a mapping")
        return None
    unknown = set(raw) - ALLOWED_KEYS
    if unknown:
        err(f"unknown keys {sorted(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        err(f"name {name!r} must match bh.cron.<slug>")
        name = str(name)
    where = f"{where} {name}"
    owner = str(raw.get("owner", "")).lower()
    if owner not in seats:
        err(f"owner {owner!r} is not a registered seat")
    kind = raw.get("kind", "job")
    if kind not in ("job", "resident"):
        err(f"kind {kind!r} must be job|resident")
    status = raw.get("status", "active")
    if status not in ("active", "disabled", "retired"):
        err(f"status {status!r} must be active|disabled|retired")
    hs = raw.get("hosts")
    if hs == "all":
        host_list = ["all"]
    elif isinstance(hs, list) and hs and all(isinstance(h, str) for h in hs):
        host_list = list(hs)
        bad = [h for h in hs if h not in hosts]
        if bad:
            err(f"hosts {bad} not in agent-slots/cluster hosts")
    else:
        err("hosts must be a non-empty list or 'all'")
        host_list = []
    applies_here = host is not None and ("all" in host_list or host in host_list)

    schedule: dict = {}
    sched = raw.get("schedule")
    if kind == "job":
        if not isinstance(sched, dict) or len(sched) != 1 or not ({"cron", "every"} & set(sched)):
            err("schedule must be exactly one of {cron: ...} or {every: ...}")
        elif "cron" in sched:
            problem = validate_cron(sched["cron"])
            if problem:
                err(f"cron {sched['cron']!r}: {problem}")
            schedule = {"cron": " ".join(str(sched["cron"]).split())}
        else:
            secs = every_seconds(sched["every"])
            if secs is None:
                err(f"every {sched['every']!r} must look like 5s|30s|2m|6h")
            schedule = {"every": str(sched["every"]), "every_sec": secs or 0}
    elif sched is not None:
        err("resident jobs have no schedule")

    ex = raw.get("exec")
    exec_spec: dict = {}
    if not isinstance(ex, dict) or not isinstance(ex.get("script"), str):
        err("exec.script is required")
    else:
        unknown = set(ex) - EXEC_KEYS
        if unknown:
            err(f"unknown exec keys {sorted(unknown)}")
        args = ex.get("args", [])
        if not isinstance(args, list) or not all(isinstance(a, (str, int, float)) for a in args):
            err("exec.args must be a list of scalars")
            args = []
        interp = ex.get("interpreter")
        if interp is not None and not (isinstance(interp, str) or (isinstance(interp, list) and interp
                                                                    and all(isinstance(i, str) for i in interp))):
            err("exec.interpreter must be a string or a non-empty argv list")
        script = ex["script"]
        exec_spec = {"script": script, "args": [str(a) for a in args],
                     "interpreter": ([interp] if isinstance(interp, str) else interp) if interp else None,
                     "stdout": ex.get("stdout")}
        if status == "active":
            if script.startswith("/") or script.startswith("$"):
                # Host-bound absolute script: it can only be checked on a host the job runs on.
                if applies_here and not Path(expand(script, work, host or "")).is_file():
                    err(f"script {script} does not exist on this host")
            elif not (work / script).is_file():
                err(f"script {script} does not exist in Work")

    timeout = raw.get("timeout_sec", 60 if kind == "job" else None)
    if kind == "job" and (not isinstance(timeout, int) or not 1 <= timeout <= 86400):
        err("timeout_sec must be an int in 1..86400")
    if raw.get("concurrency", "skip") != "skip":
        err("concurrency must be skip")
    catch_up = raw.get("catch_up", "once")
    if catch_up not in ("once", "none"):
        err("catch_up must be once|none")
    gate = raw.get("gate", "allowed")
    if gate not in ("allowed", "gated"):
        err("gate must be allowed|gated")
    ncs, legacy_pat = raw.get("ncs"), raw.get("pat")
    if ncs is None:
        ncs = legacy_pat                      # legacy spelling (PAT -> NCS metabolism, Arthur 2026-10-01)
    elif legacy_pat is not None and legacy_pat != ncs:
        err(f"ncs {ncs!r} and legacy pat {legacy_pat!r} disagree (keep only ncs)")
    if gate == "gated":
        if not isinstance(ncs, str) or not (work / ncs).is_file():
            err(f"gated job needs ncs: <existing repo-relative NCS file>, got {ncs!r}")
    mcf = raw.get("max_consecutive_failures", 5)
    if not isinstance(mcf, int) or mcf < 1:
        err("max_consecutive_failures must be an int >= 1")
    cool = raw.get("breaker_cooldown_sec", 0)
    if not isinstance(cool, int) or cool < 0:
        err("breaker_cooldown_sec must be an int >= 0")
    storm = raw.get("storm_policy", "normal")
    if storm not in ("normal", "critical"):
        err("storm_policy must be normal|critical")
    notify = raw.get("notify") or {"thread": owner}
    if not isinstance(notify, dict) or set(notify) != {"thread"}:
        err("notify must be {thread: <seat>} (failure sink is Thread)")
        notify = {"thread": owner}
    elif str(notify["thread"]).lower() not in seats:
        err(f"notify.thread {notify['thread']!r} is not a registered seat")
    restart = None
    if kind == "resident":
        r = raw.get("restart") or {}
        if not isinstance(r, dict) or set(r) - RESTART_KEYS:
            err(f"restart keys must be within {sorted(RESTART_KEYS)}")
            r = {}
        restart = {"backoff_sec": r.get("backoff_sec", [5, 15, 60, 300, 900]),
                   "max_restarts": r.get("max_restarts", 10), "window_sec": r.get("window_sec", 3600),
                   "hold_exit_codes": r.get("hold_exit_codes", [])}
        if (not isinstance(restart["backoff_sec"], list) or not restart["backoff_sec"]
                or not all(isinstance(b, int) and b >= 0 for b in restart["backoff_sec"])):
            err("restart.backoff_sec must be a non-empty list of ints")
        if not isinstance(restart["hold_exit_codes"], list):
            err("restart.hold_exit_codes must be a list")
    elif "restart" in raw:
        err("restart applies to resident jobs only")
    activation = raw.get("activation", "always")
    demand = None
    idle_stop = None
    if activation not in ("always", "demand"):
        err("activation must be always|demand")
    if activation == "demand":
        if kind != "resident":
            err("activation: demand applies to resident jobs only")
        d = raw.get("demand")
        if not isinstance(d, dict) or not isinstance(d.get("file"), str) or set(d) - DEMAND_KEYS:
            err(f"demand must be a mapping with file: <path> (keys within {sorted(DEMAND_KEYS)})")
            d = {"file": ""}
        stale = d.get("stale_sec", 60)
        if not isinstance(stale, int) or not 5 <= stale <= 3600:
            err("demand.stale_sec must be an int in 5..3600")
        idle_stop = raw.get("idle_stop_sec", 300)
        if not isinstance(idle_stop, int) or not 1 <= idle_stop <= 86400:
            err("idle_stop_sec must be an int in 1..86400")
        demand = {"file": d.get("file", ""), "stale_sec": stale,
                  "state_file": d.get("state_file") or str(Path(d.get("file") or ".").parent / "engine-state.json")}
    elif "demand" in raw or "idle_stop_sec" in raw:
        err("demand / idle_stop_sec need activation: demand")

    return {
        "name": name, "owner": owner, "hosts": host_list, "kind": kind, "schedule": schedule,
        "exec": exec_spec, "timeout_sec": timeout, "catch_up": catch_up, "gate": gate, "ncs": ncs,
        "effect": raw.get("effect"), "max_consecutive_failures": mcf, "breaker_cooldown_sec": cool,
        "storm_policy": storm, "restart": restart, "notify": {"thread": str(notify.get("thread", owner)).lower()},
        "status": status, "note": raw.get("note"), "source": where.split(" ")[0],
        "activation": activation, "idle_stop_sec": idle_stop, "demand": demand,
    }


def resident_guard_errors(work: Path, jobs: list[dict]) -> list[str]:
    """共用機常駐預算（PO-Heron 12-08 13:28）：active 作業凡排到共用機（.bh/config/shared-hosts.json），
    以作業名為 id 過 resident_guard；12-08 已存在的作業列在 resident-baseline.json，不追溯；新作業要附
    .bh/config/resident-specs/<name>.json。GATE 就整份 registry 不編譯（引擎留用上一份 last-good）。
    work 底下沒有 shared-hosts.json（測試用的暫存 work）時不檢查。"""
    work = Path(work)
    if not (work / ".bh/config/shared-hosts.json").exists():
        return []
    gp = HERE.parent / "po" / "resident_guard.py"
    try:
        spec = importlib.util.spec_from_file_location("resident_guard", gp)
        rg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(rg)
        cfg = rg.rbl.load_cfg(work / ".bh/config/shared-hosts.json")
    except Exception as exc:  # 守門本身壞了就不放行（fail closed）
        return [f"resident_guard unavailable ({gp}): {type(exc).__name__}: {exc}"]
    out = []
    for j in jobs:
        if j.get("status") != "active":
            continue
        hosts = list(cfg["shared_hosts"]) if "all" in j["hosts"] else j["hosts"]
        for h in hosts:
            if h not in cfg["shared_hosts"]:
                continue
            r = rg.check(h, entry_id=j["name"], source="bh-cron.d/" + str(j.get("source", "")), work=work, cfg=cfg, log=False)
            if r["state"] == "GATE":
                out.append(rg.summary(r))
    return out


def compile_registry(work: Path, host: str | None = None, cron_dir: Path | None = None) -> dict:
    """Compile every bh-cron.d file into one registry dict or raise CompileError (never partial)."""
    work = Path(work)
    files = source_files(work, cron_dir)
    errors: list[str] = []
    if not files:
        raise CompileError(["no .bh/config/bh-cron.d/*.yaml files"])
    try:
        hosts = known_hosts(work)
        seats = registered_seats(work)
    except (OSError, yaml.YAMLError, AttributeError) as exc:
        raise CompileError([f"slot/cluster config unreadable: {exc}"]) from exc
    if host is not None and host not in hosts:
        errors.append(f"engine host {host!r} is not a known slot host")
    jobs: list[dict] = []
    for path in files:
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            errors.append(f"{path.name}: unparseable: {exc}")
            continue
        if isinstance(data, dict):
            data = data.get("jobs")
        if not isinstance(data, list):
            errors.append(f"{path.name}: must be a list of jobs or a mapping with jobs:")
            continue
        for i, raw in enumerate(data):
            job = _job(raw, f"{path.name}[{i}]", work, hosts, seats, host, errors)
            if job:
                job["source"] = path.name
                jobs.append(job)
    errors.extend(resident_guard_errors(work, jobs))
    names = [j["name"] for j in jobs]
    dupes = sorted({n for n in names if names.count(n) > 1})
    if dupes:
        errors.append(f"duplicate job names {dupes}")
    if not jobs:
        errors.append("registry compiled to zero jobs")
    if errors:
        raise CompileError(errors)
    body = {"schema": SCHEMA, "jobs": jobs,
            "sources": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}
    body["sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    body["sources_fingerprint"] = sources_fingerprint(files, work, host)
    return body


def jobs_for_host(registry: dict, host: str) -> list[dict]:
    return [j for j in registry.get("jobs", [])
            if "all" in j["hosts"] or host in j["hosts"]]


def main(argv: list[str] | None = None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Compile + lint .bh/config/bh-cron.d (read-only)")
    p.add_argument("--work", default=os.environ.get("WORK_ROOT") or str(HERE.parents[2]))
    p.add_argument("--host")
    p.add_argument("--cron-dir", type=Path, help="explicit registry directory; never merges the default registry")
    p.add_argument("--json", action="store_true")
    a = p.parse_args(argv)
    try:
        reg = compile_registry(Path(a.work), a.host, a.cron_dir)
    except CompileError as exc:
        out = {"ok": False, "errors": exc.errors}
        print(json.dumps(out, indent=2) if a.json else "\n".join(["COMPILE FAILED"] + exc.errors))
        return 1
    out = {"ok": True, "sha256": reg["sha256"], "jobs": len(reg["jobs"]),
           "host_jobs": [j["name"] for j in jobs_for_host(reg, a.host)] if a.host else None}
    print(json.dumps(out, indent=2) if a.json else f"COMPILED {out['jobs']} jobs sha256={reg['sha256'][:12]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
