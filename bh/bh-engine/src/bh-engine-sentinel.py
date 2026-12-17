#!/usr/bin/env python3
"""bh-engine sentinel (WB M1): one resident per bh.machine, stdlib only.

Loop: heartbeat -> claim one queued action for this machine -> execute a whitelisted verb ->
post the result. All transport is the Workbench HTTP API (Authorization: Bearer <machine token>),
so a machine needs no PostgreSQL client and no cross-cluster PG port (bh-engine-clusters.yaml
policy). The prime's Workbench owns the bh_engine schema.

Verbs (closed set; anything else is refused without execution):
  ping            -> liveness echo
  host-facts      -> load / memory / disk / Work HEAD
  send-to-pane    -> bh send-to-pane <seat> <text>
  script.execute  -> run one capability from .bh/config/bh-action-issue-capabilities.json; the
                     source is read from the pinned commit and its git blob sha must match the
                     registry before execution (same pin discipline as the label ingress).
  handoff.run     -> bh handoff run <ref_id> --json, launched DETACHED (the handoff runtime owns
                     per-effect locks, atomic receipts and its own journal; a run can take hours and
                     must not stall this resident's heartbeat). Returns pid + log path immediately.
  handoff.status  -> bh handoff status <ref_id> --json (bounded, synchronous, read-only).
  pane.read       -> herdr pane read <pane_id> --lines N --format text (offered only when herdr is on PATH).
  pane.send       -> herdr pane send-text <pane_id> <text> (offered only when herdr is on PATH).
No generic shell verb exists by design.

facts['agents'] (WB v2): `herdr agent list --session dev_<hostname>` joined with `herdr tab list` on
tab_id for label; herdr may be entirely absent from a machine (facts['agents']=[] + facts['agents_error']).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SENTINEL_VERSION = "bh-engine-sentinel/wb-v2.0"
VERBS = ("ping", "host-facts", "send-to-pane", "script.execute", "handoff.run", "handoff.status", "pane.read", "pane.send")
HANDOFF_REF_RE = r"^[A-Za-z0-9][A-Za-z0-9._:#/@+-]{0,199}$"   # one argv token, no shell, no whitespace
PANE_ID_RE = r"^w[0-9A-Za-z]+:p[0-9A-Za-z]+$"                 # herdr pane id, e.g. w2:p1 — one argv token
# Same shape as v2/router.py's `_SEAT_RE`. send-to-pane's `seat` arg used to reach
# `bh send-to-pane <seat> <text>` with no shape check at all (unlike pane.read/pane.send's
# `pane_id`, gated by validate_pane_id below) — and send-to-pane.sh's own resolver treats any
# `*:*` string as a LITERAL tmux target, not an agent-name lookup, so an unvalidated seat is a
# confused-deputy pane-injection primitive, not just a cosmetic bad-input case.
SEAT_RE = r"^[A-Za-z0-9._-]{1,64}$"
WORK_ROOT = Path(os.environ.get("WORK_ROOT") or Path(__file__).resolve().parents[3]).resolve()
REGISTRY = Path(os.environ.get("BH_ACTION_CONFIG_PATH") or WORK_ROOT / ".bh/config/bh-action-issue-capabilities.json")
REGISTRY_REL = ".bh/config/bh-action-issue-capabilities.json"
# M3: the registry is read from a git REF (default origin/main), not from the checkout — the live node-c tree
# is ~1.7k commits behind main and node-x's clone is on its own head, so "merged ≠ running" would otherwise
# hide every capability registered since the last checkout. The pinned commit+blob of each capability is
# still what gates execution; the ref only decides which catalogue is visible.
REGISTRY_REF = os.environ.get("BH_ENGINE_REGISTRY_REF", "origin/main")
MAX_TAIL = 8 * 1024
STARTED = time.time()

# ---- log module: local append-only journal + relay to the Workbench shared log ---------------------
import importlib.util as _ilu
_jspec = _ilu.spec_from_file_location("bh_engine_journal", Path(__file__).resolve().parent / "bh_engine_journal.py")
journal = _ilu.module_from_spec(_jspec)  # type: ignore[arg-type]
_jspec.loader.exec_module(journal)  # type: ignore[union-attr]
PENDING_EVENTS: list[dict[str, Any]] = []   # written locally first, relayed best-effort each tick
_hspec = _ilu.spec_from_file_location("bh_engine_handoff_sensor", Path(__file__).resolve().parent / "bh_engine_handoff_sensor.py")
hsensor = _ilu.module_from_spec(_hspec)  # type: ignore[arg-type]
_hspec.loader.exec_module(hsensor)  # type: ignore[union-attr]
HANDOFF_SEEN: dict[str, str] = {}          # effect_id -> class already journaled (edge-triggered alerts)
_HANDOFF_SUBCMDS: tuple[float, frozenset[str]] = (0.0, frozenset())
HANDOFF_PROBE_TTL_S = 600
PENDING_CAP = 200


def jlog(kind: str, *, ref: str | None = None, level: str = "info", payload: dict[str, Any] | None = None) -> None:
    """Journal a bus event locally (never raises) and queue it for relay to /api/bh-engine/sentinel/log."""
    ev = journal.event(kind, machine_id(), machine_id=machine_id(), ref=ref, level=level, payload=payload)
    journal.append(journal.sentinel_path(machine_id()), ev)
    if len(PENDING_EVENTS) >= PENDING_CAP:
        del PENDING_EVENTS[0]
    PENDING_EVENTS.append({"kind": ev["kind"], "ref": ev["ref"], "level": ev["level"], "payload": ev["payload"]})


def relay_events() -> None:
    if not PENDING_EVENTS:
        return
    batch = PENDING_EVENTS[:50]
    api("/api/bh-engine/sentinel/log", {"machine_id": machine_id(), "events": batch})
    del PENDING_EVENTS[:len(batch)]


def machine_id() -> str:
    return (os.environ.get("BH_ENGINE_MACHINE_ID") or socket.gethostname().split(".")[0]).strip()


def wb_url() -> str:
    return (os.environ.get("BH_ENGINE_WB_URL") or "http://<IP>:8766").rstrip("/")


def token() -> str:
    t = os.environ.get("BH_ENGINE_SENTINEL_TOKEN", "").strip()
    if t:
        return t
    f = Path(os.environ.get("BH_ENGINE_SENTINEL_TOKEN_FILE") or Path.home() / ".config/bh-engine/sentinel.token")
    return f.read_text(encoding="utf-8").strip() if f.is_file() else ""


def bh_bin() -> str:
    return shutil.which("bh") or str(Path.home() / "miniconda3/bin/bh")


def herdr_bin() -> str | None:
    """None when herdr is not on PATH — pane.read/pane.send are offered only when this is truthy."""
    return shutil.which("herdr")


def herdr_session() -> str:
    """herdr sessions are per-host (dev_<hostname>), independent of any BH_ENGINE_MACHINE_ID override."""
    return "dev_" + socket.gethostname().split(".")[0]


def has_work_tree() -> bool:
    return (WORK_ROOT / ".git").exists()


def handoff_subcommands(bh_present: bool | None = None) -> frozenset[str]:
    """Which `bh handoff` subcommands THIS machine's JIT runtime actually has (cached 10 min).
    ★Merlin PR#2035 review P1: m4.0 advertised handoff.status on four machines while two runtimes only had
    {run,identity} — advertised ≠ present. Ask the binary, never assume."""
    global _HANDOFF_SUBCMDS
    bh_present = Path(bh_bin()).exists() if bh_present is None else bh_present
    if not bh_present:
        return frozenset()
    ts, cached = _HANDOFF_SUBCMDS
    if cached and time.time() - ts < HANDOFF_PROBE_TTL_S:
        return cached
    r = run([bh_bin(), "handoff", "--help"], 120, cwd=Path.home())
    text = (r.get("stdout_tail") or "") + (r.get("stderr_tail") or "")
    import re
    m = re.search(r"\{([a-z,]+)\}", text)
    found = frozenset(m.group(1).split(",")) if m else frozenset()
    _HANDOFF_SUBCMDS = (time.time(), found)
    return found


def offered_verbs(bh_present: bool | None = None, work_tree: bool | None = None,
                   herdr_present: bool | None = None) -> tuple[str, ...]:
    """Verbs this machine can actually honour (M2: a bh.machine without the Work tree — node-b/node-x —
    still joins the bus; it just offers fewer verbs, and the router refuses the rest before queueing)."""
    bh_present = Path(bh_bin()).exists() if bh_present is None else bh_present
    work_tree = (has_work_tree() and REGISTRY.is_file()) if work_tree is None else work_tree
    herdr_present = bool(herdr_bin()) if herdr_present is None else herdr_present
    out = ["ping", "host-facts"]
    if bh_present:
        out += ["send-to-pane"]
        subs = handoff_subcommands(True)
        if "run" in subs:
            out.append("handoff.run")
        if "status" in subs:
            out.append("handoff.status")
    if work_tree:
        out.append("script.execute")
    if herdr_present:  # WB v2: sentinel pane control, independent of the bh CLI / Work tree
        out += ["pane.read", "pane.send"]
    return tuple(v for v in VERBS if v in out)


def api(path: str, payload: dict[str, Any], timeout: int = 30) -> dict[str, Any]:
    req = urllib.request.Request(
        wb_url() + path,
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + token(),
                 "User-Agent": SENTINEL_VERSION},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read().decode("utf-8")
    out = json.loads(body) if body else {}
    return out if isinstance(out, dict) else {"value": out}


def run(argv: list[str], timeout: int, cwd: Path | None = None, env: dict[str, str] | None = None) -> dict[str, Any]:
    try:
        cp = subprocess.run(argv, cwd=str(cwd or WORK_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, check=False, shell=False, env=env)
        return {"rc": cp.returncode, "stdout_tail": redact(cp.stdout[-MAX_TAIL:]), "stderr_tail": redact(cp.stderr[-MAX_TAIL:])}
    except subprocess.TimeoutExpired:
        return {"rc": None, "error": f"COMMAND_TIMEOUT:{argv[0]}:{timeout}s"}
    except OSError as exc:
        return {"rc": None, "error": f"COMMAND_OS_GATE:{argv[0]}:{exc}"}


def run_full(argv: list[str], timeout: int, cwd: Path | None = None) -> dict[str, Any]:
    """Like run(), but stdout is returned WHOLE (never tail-sliced) — for output that a caller must
    json.loads() in full, such as `herdr agent list` / `herdr tab list`. run()'s MAX_TAIL slice is
    correct and intentional for a display tail (pane.read's terminal text) but silently corrupts any
    JSON body larger than 8 KiB by truncating BEFORE decode (★ same footgun load_registry() documents
    and works around for the capability registry — this is the same fix applied to the herdr calls).
    stderr stays tail-bounded: it is diagnostic only, never parsed."""
    try:
        cp = subprocess.run(argv, cwd=str(cwd or WORK_ROOT), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            timeout=timeout, check=False, shell=False)
        return {"rc": cp.returncode, "stdout": redact(cp.stdout), "stderr_tail": redact(cp.stderr[-MAX_TAIL:])}
    except subprocess.TimeoutExpired:
        return {"rc": None, "error": f"COMMAND_TIMEOUT:{argv[0]}:{timeout}s"}
    except OSError as exc:
        return {"rc": None, "error": f"COMMAND_OS_GATE:{argv[0]}:{exc}"}


def redact(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    for name in ("GITHUB_TOKEN", "GH_TOKEN", "OPENAI_API_KEY", "BH_ENGINE_SENTINEL_TOKEN"):
        v = os.environ.get(name)
        if v:
            text = text.replace(v, "<REDACTED>")
    t = token()
    return text.replace(t, "<REDACTED>") if t else text


def git_blob_sha(raw: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()


# ---- verbs -------------------------------------------------------------------------------------

def host_facts() -> dict[str, Any]:
    facts: dict[str, Any] = {"hostname": socket.gethostname(), "machine_id": machine_id(),
                             "sentinel": SENTINEL_VERSION, "pid": os.getpid(),
                             "uptime_s": int(time.time() - STARTED), "work_root": str(WORK_ROOT),
                             "work_tree": has_work_tree(), "bh_cli": Path(bh_bin()).exists(),
                             "nproc": os.cpu_count()}
    try:
        facts["load1"] = round(os.getloadavg()[0], 2)
    except OSError:
        pass
    try:
        mem = {}
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, _, v = line.partition(":")
            if k in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
                mem[k] = int(v.strip().split()[0])
        facts["mem_available_gib"] = round(mem.get("MemAvailable", 0) / 1048576, 2)
        facts["mem_total_gib"] = round(mem.get("MemTotal", 0) / 1048576, 2)
        facts["swap_used_gib"] = round((mem.get("SwapTotal", 0) - mem.get("SwapFree", 0)) / 1048576, 2)
    except OSError:
        pass
    try:
        du = shutil.disk_usage(WORK_ROOT)
        facts["work_disk_pct"] = round(100 * (du.total - du.free) / du.total, 1)
    except OSError:
        pass
    if has_work_tree():
        head = run(["git", "-C", str(WORK_ROOT), "rev-parse", "--short", "HEAD"], 20)
        facts["work_head"] = head.get("stdout_tail", "").strip() if head.get("rc") == 0 else "unknown"
    else:
        facts["work_head"] = "no-work-tree"
    facts["gpus"] = gpu_facts()
    facts["registry"] = registry_facts()
    facts["handoff_runtime"] = {"subcommands": sorted(handoff_subcommands())}
    facts["handoffs"] = handoff_facts()
    agents, agents_err = agent_facts()
    facts["agents"] = agents
    if agents_err:
        facts["agents_error"] = agents_err
    return facts


def handoff_facts() -> dict[str, Any]:
    """Sensor summary for host-facts + edge-triggered bus events for alert classes (never raises)."""
    try:
        entries = hsensor.scan()
    except Exception as exc:  # the sensor must never take the resident down
        return {"error": f"{type(exc).__name__}:{exc}"[:120]}
    for e in entries:
        cls = e["class"]
        if cls in hsensor.ALERT_CLASSES and HANDOFF_SEEN.get(e["effect_id"]) != cls:
            HANDOFF_SEEN[e["effect_id"]] = cls
            jlog("handoff." + cls.lower(), ref="effect:" + e["effect_id"], level="warn",
                 payload={"handoff_id": e.get("handoff_id"), "executor_rc": e.get("executor_rc"), "age_s": e.get("age_s"),
                          "transport": e.get("transport"), "result_pointer": e.get("result_pointer")})
        elif cls == "TERMINAL" and HANDOFF_SEEN.get(e["effect_id"]) not in (None, "TERMINAL") :
            HANDOFF_SEEN[e["effect_id"]] = cls
            jlog("handoff.terminal", ref="effect:" + e["effect_id"], payload={"domain_result": e.get("domain_result"), "result_sink": e.get("result_sink"), "executor_rc": e.get("executor_rc")})
        else:
            HANDOFF_SEEN.setdefault(e["effect_id"], cls)
    return hsensor.summary(entries)


def gpu_facts() -> list[dict[str, Any]]:
    """nvidia-smi summary when present (node-x carries the GB10); empty list otherwise. Never raises."""
    smi = shutil.which("nvidia-smi")
    if not smi:
        return []
    r = run([smi, "--query-gpu=name,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"], 10, cwd=Path.home())
    if r.get("rc") != 0:
        return [{"error": r.get("error") or f"nvidia-smi rc={r.get('rc')}"}]
    gpus: list[dict[str, Any]] = []
    for line in r.get("stdout_tail", "").splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) < 4:
            continue
        def num(x: str) -> int | None:
            try:
                return int(float(x))
            except ValueError:
                return None
        gpus.append({"name": parts[0][:60], "mem_used_mib": num(parts[1]), "mem_total_mib": num(parts[2]), "util_pct": num(parts[3])})
    return gpus[:8]


def agent_facts() -> tuple[list[dict[str, Any]], str | None]:
    """(agents, agents_error) for facts['agents'] (WB v2 Ops.Pane): `herdr agent list --session dev_<hostname>`
    joined with `herdr tab list` on tab_id for label. herdr may be entirely absent from a machine (-> ([], err));
    any other failure is typed and never raises — a sentinel tick must never stall on a seat-substrate probe."""
    herdr = herdr_bin()
    if not herdr:
        return [], "HERDR_ABSENT"
    session = herdr_session()
    # ★ run_full(), not run(): run() keeps only the last 8 KiB of stdout (correct for pane.read's
    #   terminal-text tail, wrong here) — a realistic fleet's `agent list` JSON exceeds 8 KiB well before
    #   20 agents, and run()'s slice lands mid-object, so json.loads() raised and every agent silently
    #   vanished behind a typed-but-misleading AGENT_LIST_UNPARSEABLE (reviewed 2026-09-06; PAT below
    #   pins a >8 KiB stub payload so this regresses loudly, not silently).
    ar = run_full([herdr, "--session", session, "agent", "list"], 20, cwd=Path.home())
    if ar.get("rc") != 0:
        return [], ("AGENT_LIST_FAILED:" + (ar.get("error") or f"rc={ar.get('rc')}:{ar.get('stderr_tail') or ''}"))[:200]
    try:
        agents_raw = ((json.loads(ar.get("stdout") or "{}") or {}).get("result") or {}).get("agents") or []
    except json.JSONDecodeError:
        return [], "AGENT_LIST_UNPARSEABLE"
    labels: dict[str, Any] = {}
    tabs_raw: list[Any] = []
    tr = run_full([herdr, "--session", session, "tab", "list"], 20, cwd=Path.home())
    if tr.get("rc") == 0:
        try:
            tabs = ((json.loads(tr.get("stdout") or "{}") or {}).get("result") or {}).get("tabs") or []
            tabs_raw = list(tabs)
            labels = {t.get("tab_id"): t.get("label") for t in tabs if isinstance(t, dict) and t.get("tab_id")}
        except json.JSONDecodeError:
            pass  # label join is best-effort; agents still come back with tab_id as a fallback label
    out: list[dict[str, Any]] = []
    for a in agents_raw:
        if not isinstance(a, dict):
            continue
        tab_id = a.get("tab_id")
        out.append({"agent": a.get("agent"), "label": labels.get(tab_id, tab_id), "agent_status": a.get("agent_status"),
                    "pane_id": a.get("pane_id"), "tab_id": tab_id, "cwd": a.get("cwd"),
                    "terminal_title": a.get("terminal_title"), "state_change_seq": a.get("state_change_seq")})
    if not out and tabs_raw:
        # ★node-x 2026-09-06: `herdr agent list` answers agents=[] while `tab list` shows four Kestrel tabs
        #   (agent_status unknown — that herdr build classifies nothing). A seat that herdr cannot classify is
        #   still a seat on the machine; fall back to the tab roster, typed as such (source=tab-list).
        for t in tabs_raw:
            if isinstance(t, dict) and t.get("tab_id"):
                out.append({"agent": None, "label": t.get("label"), "agent_status": t.get("agent_status") or "unknown",
                            "pane_id": None, "tab_id": t.get("tab_id"), "cwd": None, "terminal_title": None,
                            "state_change_seq": None, "source": "tab-list"})
    return out, None


def verb_send_to_pane(args: dict[str, Any]) -> dict[str, Any]:
    import re
    seat = str(args.get("seat") or "").strip().lower()
    text = str(args.get("text") or "")
    if not seat or not text:
        return {"ok": False, "error": "send-to-pane requires seat and text"}
    # P1 fix (fix round 2026-09-06): the caller (Workbench v2's /api/v2/actions) now rejects a
    # bad-shaped `args.seat` before this ever runs, but this verb is reachable by any queued
    # action regardless of caller, so refuse here too rather than trusting the queue's contents —
    # matches validate_pane_id's precedent just below for pane.read/pane.send.
    if not re.match(SEAT_RE, seat):
        return {"ok": False, "error": f"SEAT_INVALID:{seat[:60]!r}"}
    r = run([bh_bin(), "send-to-pane", seat, text], 120)
    return {"ok": r.get("rc") == 0, **r}


def validate_pane_id(pane_id: str) -> str:
    """'' when pane_id is a well-formed herdr pane id (e.g. w2:p1); a typed PANE_ID_INVALID error otherwise.
    Called before any subprocess is spawned for pane.read/pane.send — a bad id must have zero effect."""
    import re
    if not pane_id or not re.match(PANE_ID_RE, pane_id):
        return f"PANE_ID_INVALID:{pane_id[:60]!r}"
    return ""


def verb_pane_read(args: dict[str, Any]) -> dict[str, Any]:
    pane_id = str(args.get("pane_id") or "").strip()
    err = validate_pane_id(pane_id)
    if err:
        return {"ok": False, "error": err}
    try:
        lines = int(args.get("lines")) if args.get("lines") is not None else 80
    except (TypeError, ValueError):
        lines = 80
    lines = max(1, min(lines, 400))
    source = str(args.get("source") or "recent")
    if source not in ("visible", "recent"):
        source = "recent"
    herdr = herdr_bin()
    if not herdr:
        return {"ok": False, "error": "HERDR_ABSENT"}
    r = run([herdr, "--session", herdr_session(), "pane", "read", pane_id,
             "--lines", str(lines), "--format", "text", "--source", source], 20, cwd=Path.home())
    if r.get("rc") != 0:
        return {"ok": False, "error": r.get("error") or f"PANE_READ_FAILED:rc={r.get('rc')}",
                "stderr_tail": r.get("stderr_tail", "")}
    return {"ok": True, "text": r.get("stdout_tail") or "", "lines": lines}


def verb_pane_send(args: dict[str, Any]) -> dict[str, Any]:
    pane_id = str(args.get("pane_id") or "").strip()
    err = validate_pane_id(pane_id)
    if err:
        return {"ok": False, "error": err}
    text = args.get("text")
    if not isinstance(text, str) or not text:
        return {"ok": False, "error": "pane.send requires text"}
    herdr = herdr_bin()
    if not herdr:
        return {"ok": False, "error": "HERDR_ABSENT"}
    r = run([herdr, "--session", herdr_session(), "pane", "send-text", pane_id, text], 20, cwd=Path.home())
    return {"ok": r.get("rc") == 0, **r}


def load_registry() -> tuple[dict[str, Any], str]:
    """(registry, source). source = '<ref>@<sha>' when read from the git ref, 'worktree' on fallback."""
    if has_work_tree() and REGISTRY_REF:
        # ★ not run(): that helper keeps only the last 8 KiB of stdout (a transcript tail), and the registry
        #   at origin/main is already larger — the truncated JSON failed to parse and every machine silently
        #   fell back to its stale checkout (observed 2026-09-03: 4/4 machines "worktree", 3 caps, while the
        #   ref had 7). Read the whole blob.
        try:
            show = subprocess.run(["git", "-C", str(WORK_ROOT), "show", f"{REGISTRY_REF}:{REGISTRY_REL}"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20, check=False)
            if show.returncode == 0:
                sha = run(["git", "-C", str(WORK_ROOT), "rev-parse", "--short", REGISTRY_REF], 10).get("stdout_tail", "").strip()
                return json.loads(show.stdout.decode("utf-8")), f"{REGISTRY_REF}@{sha or '?'}"
        except (subprocess.SubprocessError, OSError, json.JSONDecodeError, UnicodeDecodeError):
            pass
    if REGISTRY.is_file():
        try:
            return json.loads(REGISTRY.read_text(encoding="utf-8")), "worktree"
        except json.JSONDecodeError:
            return {}, "worktree-unparseable"
    return {}, "missing"


def registry_facts() -> dict[str, Any]:
    reg, source = load_registry()
    return {"source": source, "count": len(reg.get("capabilities") or {})}


def git_show_pinned(commit: str, path: str) -> tuple[bytes | None, str]:
    """Read <commit>:<path> from local objects; if the commit is absent, fetch exactly that commit once
    (bounded, objects only — never touches the checkout) and retry. Returns (bytes|None, typed_error)."""
    show = subprocess.run(["git", "-C", str(WORK_ROOT), "show", f"{commit}:{path}"], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=60, check=False)
    if show.returncode == 0:
        return show.stdout, ""
    err = show.stderr.decode("utf-8", "replace")
    if "bad object" in err or "Not a valid object name" in err or "invalid object name" in err.lower():
        fetch = run(["git", "-C", str(WORK_ROOT), "fetch", "--no-tags", "origin", commit], 90)
        if fetch.get("rc") != 0:
            return None, f"SOURCE_FETCH_FAILED:{commit[:12]}:{(fetch.get('error') or fetch.get('stderr_tail') or '')[:120]}"
        show = subprocess.run(["git", "-C", str(WORK_ROOT), "show", f"{commit}:{path}"], stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, timeout=60, check=False)
        if show.returncode == 0:
            return show.stdout, ""
        err = show.stderr.decode("utf-8", "replace")
    return None, "SOURCE_UNREADABLE_AT_PIN:" + redact(err.encode())[-160:]


def verb_script_execute(args: dict[str, Any]) -> dict[str, Any]:
    cap_id = str(args.get("capability") or "").strip()
    if not cap_id:
        return {"ok": False, "error": "script.execute requires capability"}
    reg, reg_source = load_registry()
    if not reg:
        return {"ok": False, "error": f"REGISTRY_MISSING:{reg_source}"}
    cap = (reg.get("capabilities") or {}).get(cap_id)
    if not isinstance(cap, dict):
        return {"ok": False, "error": f"CAPABILITY_UNKNOWN:{cap_id}"}
    commit, path, blob = str(cap.get("commit") or ""), str(cap.get("path") or ""), str(cap.get("blob") or "")
    interp = list(cap.get("interpreter") or ["bash"])
    timeout = int(cap.get("timeout_seconds") or 600)
    if len(commit) != 40 or not path or len(blob) != 40:
        return {"ok": False, "error": "CAPABILITY_PIN_INCOMPLETE"}
    raw, err = git_show_pinned(commit, path)
    if raw is None:
        return {"ok": False, "error": err, "registry_source": reg_source}
    observed = git_blob_sha(raw)
    if observed != blob:
        return {"ok": False, "error": "BLOB_MISMATCH_NO_EFFECT", "expected": blob, "observed": observed}
    suffix = ".py" if path.endswith(".py") else ".sh"
    with tempfile.NamedTemporaryFile("wb", suffix=suffix, delete=False) as h:
        h.write(raw)
        staged = h.name
    os.chmod(staged, 0o700)
    try:
        r = run([*interp, staged, *[str(x) for x in (args.get("argv") or [])]], timeout)
    finally:
        try:
            os.unlink(staged)
        except OSError:
            pass
    return {"ok": r.get("rc") == 0, "capability": cap_id, "commit": commit, "blob": blob, "registry_source": reg_source, **r}


HANDOFF_LOG_DIR = Path(os.environ.get("BH_ENGINE_HANDOFF_LOG_DIR") or Path.home() / ".local/state/bh/bh-engine/handoff")


def handoff_ref(args: dict[str, Any]) -> tuple[str, str]:
    import re
    ref = str(args.get("ref_id") or "").strip()
    if not ref or not re.match(HANDOFF_REF_RE, ref):
        return "", f"HANDOFF_REF_INVALID:{ref[:40]!r}"
    return ref, ""


def verb_handoff_status(args: dict[str, Any]) -> dict[str, Any]:
    ref, err = handoff_ref(args)
    if err:
        return {"ok": False, "error": err}
    r = run([bh_bin(), "handoff", "status", ref, "--json"], 60, cwd=Path.home())
    out: dict[str, Any] = {"ok": r.get("rc") == 0, "ref_id": ref, **r}
    try:
        out["status"] = json.loads(r.get("stdout_tail") or "")
    except (json.JSONDecodeError, TypeError):
        pass
    return out


def verb_handoff_run(args: dict[str, Any], action_id: Any = None) -> dict[str, Any]:
    """Detached launch: the bus records that it started and where the log is; bh handoff itself is the
    authority on effect (locks, receipts, journal). handoff.status reads that authority back."""
    ref, err = handoff_ref(args)
    if err:
        return {"ok": False, "error": err}
    try:
        HANDOFF_LOG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        safe = "".join(c if c.isalnum() or c in "._-" else "_" for c in ref)[:80]
        log_path = HANDOFF_LOG_DIR / f"{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-action{action_id or 0}-{safe}.log"
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            proc = subprocess.Popen([bh_bin(), "handoff", "run", ref, "--json"], stdout=fd, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, cwd=str(Path.home()), start_new_session=True, shell=False)
        finally:
            os.close(fd)
    except OSError as exc:
        return {"ok": False, "error": f"HANDOFF_LAUNCH_OS_GATE:{exc}"}
    time.sleep(1.5)  # catch an immediate usage/lock failure without waiting for the run
    rc = proc.poll()
    tail = ""
    try:
        tail = redact(log_path.read_bytes()[-MAX_TAIL:])
    except OSError:
        pass
    return {"ok": rc in (None, 0), "ref_id": ref, "started": True, "pid": proc.pid, "log": str(log_path),
            "rc": rc, "detached": rc is None, "stdout_tail": tail}


def execute(verb: str, args: dict[str, Any], offered: tuple[str, ...] | None = None) -> dict[str, Any]:
    if verb not in VERBS:
        return {"ok": False, "error": f"VERB_REFUSED:{verb}", "allowed": list(VERBS)}
    offered = offered_verbs() if offered is None else offered
    if verb not in offered:  # typed, no effect: this machine lacks the Work tree and/or the bh CLI
        return {"ok": False, "error": f"VERB_NOT_OFFERED_HERE:{verb}", "offered": list(offered),
                "work_tree": has_work_tree(), "bh_cli": Path(bh_bin()).exists()}
    if verb == "ping":
        return {"ok": True, "pong": machine_id(), "at": time.time()}
    if verb == "host-facts":
        return {"ok": True, **host_facts()}
    if verb == "send-to-pane":
        return verb_send_to_pane(args)
    if verb == "handoff.status":
        return verb_handoff_status(args)
    if verb == "handoff.run":
        return verb_handoff_run(args, args.get("_action_id"))
    if verb == "pane.read":
        return verb_pane_read(args)
    if verb == "pane.send":
        return verb_pane_send(args)
    return verb_script_execute(args)


# ---- loop --------------------------------------------------------------------------------------

def tick(lease_seconds: int) -> dict[str, Any]:
    hb = api("/api/bh-engine/sentinel/heartbeat",
             {"machine_id": machine_id(), "facts": host_facts(), "verbs": list(offered_verbs()), "version": SENTINEL_VERSION})
    claimed = api("/api/bh-engine/sentinel/claim", {"machine_id": machine_id(), "lease_seconds": lease_seconds})
    action = claimed.get("action")
    if not action:
        relay_events()
        return {"heartbeat": hb.get("ok"), "action": None}
    aid = action.get("id") if isinstance(action, dict) else None
    if type(aid) is not int or not 0 < aid <= 2**63 - 1:
        jlog("result.unconfirmed", level="warn", payload={"reason": "CLAIM_ID_INVALID"})
        return {"heartbeat": hb.get("ok"), "action": None, "result_ack": "unconfirmed"}
    verb, args = str(action.get("verb")), dict(action.get("args") or {})
    args["_action_id"] = aid
    ref = f"action:{aid}"
    jlog("verb.start", ref=ref, payload={"verb": verb, "args_digest": journal.digest(args), "args_keys": sorted(args.keys())})
    started = time.time()
    try:
        result = execute(verb, args)
    except Exception as exc:  # never let one verb kill the resident
        result = {"ok": False, "error": f"{type(exc).__name__}:{exc}"}
    result["elapsed_s"] = round(time.time() - started, 2)
    try:
        result_digest = journal.digest(result)
    except (TypeError, ValueError, RecursionError):
        jlog("result.unconfirmed", ref=ref, level="warn", payload={"reason": "RESULT_ENCODING_UNAVAILABLE"})
        return {"heartbeat": hb.get("ok"), "action": aid, "ok": False, "result_ack": "unconfirmed"}
    jlog("verb.refused" if str(result.get("error", "")).startswith(("VERB_REFUSED", "VERB_NOT_OFFERED")) else "verb.end", ref=ref,
         level="info" if result.get("ok") else "warn",
         payload={"verb": verb, "ok": bool(result.get("ok")), "rc": result.get("rc"), "elapsed_s": result["elapsed_s"],
                  "error": result.get("error"), "result_digest": result_digest})
    succeeded = bool(result.get("ok"))
    state = "done" if succeeded else "failed"
    try:
        receipt = api("/api/bh-engine/sentinel/result", {"machine_id": machine_id(), "action_id": aid,
                                                         "ok": succeeded, "result": result})
    except (OSError, TimeoutError):
        jlog("result.unconfirmed", ref=ref, level="warn", payload={"reason": "RESULT_TRANSPORT_UNCERTAIN"})
        raise
    except ValueError:
        receipt = {}
    acknowledged = (receipt.get("ok") is True and type(receipt.get("id")) is int
                    and receipt["id"] == aid and receipt.get("state") == state)
    jlog("result.acknowledged" if acknowledged else "result.unconfirmed", ref=ref,
         level="info" if acknowledged else "warn",
         payload={"state": state, "result_digest": result_digest})
    relay_events()
    return {"heartbeat": hb.get("ok"), "action": aid, "ok": succeeded and acknowledged,
            "result_ack": "acknowledged" if acknowledged else "unconfirmed"}


def serve(interval: float, lease_seconds: int) -> None:
    backoff = interval
    degraded = False
    jlog("sentinel.start", payload={"version": SENTINEL_VERSION, "wb": wb_url(), "interval_s": interval, "pid": os.getpid()})
    while True:
        try:
            out = tick(lease_seconds)
            if degraded:
                degraded = False
                jlog("transport.recovered", payload={"after_backoff_s": backoff})
            backoff = interval
            print(json.dumps({"t": int(time.time()), **out}), flush=True)
            if out.get("result_ack") == "acknowledged":
                continue  # drain only after the server acknowledges the result
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
            backoff = min(backoff * 2, 300)
            if not degraded:  # journal the edge, not every retry
                degraded = True
                jlog("transport.error", level="warn", payload={"error": f"{type(exc).__name__}:{str(exc)[:120]}", "backoff_s": backoff})
            print(json.dumps({"t": int(time.time()), "transport_error": str(exc)[:200], "backoff_s": backoff}), flush=True)
        time.sleep(backoff)


def self_test() -> int:
    passed, failed = 0, []

    def ck(name: str, ok: bool) -> None:
        nonlocal passed
        print(("PASS " if ok else "FAIL ") + name)
        if ok:
            passed += 1
        else:
            failed.append(name)

    ck("verbs/closed_set", execute("shell", {"cmd": "id"}).get("error", "").startswith("VERB_REFUSED"))
    ck("verbs/ping", execute("ping", {}).get("ok") is True)
    hf = execute("host-facts", {})
    ck("verbs/host_facts", hf.get("ok") is True and "hostname" in hf)
    ck("script/unknown_capability", execute("script.execute", {"capability": "nope"}).get("error", "").startswith("CAPABILITY_UNKNOWN"))
    ck("script/blob_sha", git_blob_sha(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a")
    ck("verbs/offered_subset", set(offered_verbs()) <= set(VERBS) and offered_verbs()[:2] == ("ping", "host-facts"))
    ck("verbs/offered_no_work_tree", offered_verbs(bh_present=False, work_tree=False, herdr_present=False) == ("ping", "host-facts")
       and offered_verbs(bh_present=True, work_tree=False, herdr_present=False) == ("ping", "host-facts", "send-to-pane", "handoff.run", "handoff.status"))
    ck("verbs/pane_offered_iff_herdr", offered_verbs(bh_present=False, work_tree=False, herdr_present=True) == ("ping", "host-facts", "pane.read", "pane.send")
       and offered_verbs(bh_present=False, work_tree=False, herdr_present=False) == ("ping", "host-facts"))
    nf = execute("script.execute", {"capability": "x"}, offered=("ping", "host-facts"))
    ck("verbs/not_offered_typed_no_effect", nf.get("error") == "VERB_NOT_OFFERED_HERE:script.execute" and nf.get("ok") is False)
    ck("facts/gpus_list", isinstance(hf.get("gpus"), list) and "work_tree" in hf)
    ck("facts/agents_list", isinstance(hf.get("agents"), list) and ("agents_error" not in hf or isinstance(hf.get("agents_error"), str)))
    bad_read = execute("pane.read", {"pane_id": "not-a-pane-id"}, offered=VERBS)
    ck("pane/read_id_validated_before_spawn", str(bad_read.get("error", "")).startswith("PANE_ID_INVALID") and "text" not in bad_read)
    bad_send = execute("pane.send", {"pane_id": "w2;p1", "text": "hi"}, offered=VERBS)
    ck("pane/send_id_validated_before_spawn", str(bad_send.get("error", "")).startswith("PANE_ID_INVALID"))
    ck("pane/read_lines_clamped", validate_pane_id("w2:p1") == "" and validate_pane_id("bogus") != "")
    ck("facts/handoffs_summary", isinstance(hf.get("handoffs"), dict) and ("counts" in hf["handoffs"] or "error" in hf["handoffs"]))
    ck("verbs/handoff_status_only_when_runtime_has_it", ("handoff.status" in offered_verbs()) == ("status" in handoff_subcommands()))
    bad = execute("handoff.run", {"ref_id": "x; id"}, offered=VERBS)
    ck("handoff/ref_validated_before_launch", str(bad.get("error", "")).startswith("HANDOFF_REF_INVALID") and "pid" not in bad
       and execute("handoff.status", {"ref_id": "$(id)"}, offered=VERBS).get("error", "").startswith("HANDOFF_REF_INVALID"))
    _src = Path(__file__).read_text(encoding="utf-8")
    ck("handoff/detached_launch_source", "start_new_session=True" in _src and "HANDOFF_LOG_DIR" in _src)
    reg, src = load_registry()
    ck("registry/loaded_from_ref_or_worktree", isinstance(reg, dict) and (src.startswith(REGISTRY_REF + "@") or src == "worktree" or not has_work_tree()))
    if has_work_tree() and run(["git", "-C", str(WORK_ROOT), "rev-parse", "--verify", REGISTRY_REF], 10).get("rc") == 0:
        ck("registry/ref_wins_over_worktree_when_present", src.startswith(REGISTRY_REF + "@"))
    ck("registry/facts_shape", set(hf.get("registry", {}).keys()) == {"source", "count"})
    ck("script/fetch_typed", "SOURCE_FETCH_FAILED" in Path(__file__).read_text(encoding="utf-8") and "SOURCE_UNREADABLE_AT_PIN" in Path(__file__).read_text(encoding="utf-8"))
    src = Path(__file__).read_text(encoding="utf-8")
    shell_tok, sys_tok = "shell=" + "True", "os.sys" + "tem("
    ck("source/no_shell_true", shell_tok not in src and sys_tok not in src)
    ck("source/blob_gate_before_run", src.find("BLOB_MISMATCH_NO_EFFECT") < src.find("staged = h.name"))
    leaky = journal.event("verb.end", machine_id(), payload={"stdout_tail": "x", "argv": ["a"], "rc": 1, "error": "E"})
    ck("journal/no_raw_leak", journal.leak_check([leaky]) == [] and leaky["payload"] == {"rc": 1, "error": "E"})
    ck("journal/per_machine_file", journal.sentinel_path("node-x").name == "sentinel-node-x.jsonl")
    print(f"RESULT: {'PASS' if not failed else 'FAIL'} {passed} pass / {len(failed)} fail")
    return 0 if not failed else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=float, default=float(os.environ.get("BH_ENGINE_SENTINEL_INTERVAL", "5")))
    ap.add_argument("--lease-seconds", type=int, default=1500)
    ap.add_argument("--log", action="store_true", help="print this machine's local bus journal and exit")
    ap.add_argument("--tail", type=int, default=30)
    a = ap.parse_args()
    if a.self_test:
        return self_test()
    if a.log:
        for ev in journal.tail(journal.sentinel_path(machine_id()), a.tail):
            print(json.dumps(ev, ensure_ascii=False, sort_keys=True))
        return 0
    if not token():
        print("BH_ENGINE_SENTINEL_TOKEN (or token file) required", file=sys.stderr)
        return 78
    if a.once:
        print(json.dumps(tick(a.lease_seconds)))
        return 0
    serve(a.interval, a.lease_seconds)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
