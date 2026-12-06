"""M2 majority leases; PRIMARY.json is the only selected holder pointer.

No heartbeat election, priority/preemption, secret provisioning, background daemon,
or automatic electorate changes. SSH authenticates voter replies. Every voter
serializes and fsyncs its own state; the state is NOT a second primary pointer.
"""
from __future__ import annotations

import contextlib
import ctypes
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor

TTL = 30.0
RENEW_INTERVAL = 5.0
CLOCK_BOUND = 2.0
STOP_MARGIN = 5.0  # two clocks' error bounds plus one second actuator margin
RPC_TIMEOUT = 2.0
SCHEMA = "bh/cluster-primary/v2"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")


class QuorumError(RuntimeError):
    pass


def encode(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


def node():
    return socket.gethostname().split(".", 1)[0].lower()


def local_root():
    # NV and Celebi can share HOME. Never let them share a voter/fence record.
    return Path.home() / ".local/state/bh-cluster-primary" / node()


def load(path):
    return json.loads(Path(path).read_bytes())


def atomic(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink():
        raise QuorumError("STATE_SYMLINK")
    fd, name = tempfile.mkstemp(prefix=".quorum-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encode(value))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        dfd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    finally:
        if os.path.exists(name):
            os.unlink(name)


@contextlib.contextmanager
def locked(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        deadline = time.monotonic() + RPC_TIMEOUT
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise QuorumError("LOCAL_LOCK_TIMEOUT")
                time.sleep(0.01)
        yield
    finally:
        os.close(fd)


class Timex(ctypes.Structure):
    _fields_ = [("modes", ctypes.c_uint), ("offset", ctypes.c_long),
                ("freq", ctypes.c_long), ("maxerror", ctypes.c_long),
                ("esterror", ctypes.c_long), ("status", ctypes.c_int),
                ("constant", ctypes.c_long), ("precision", ctypes.c_long),
                ("tolerance", ctypes.c_long), ("sec", ctypes.c_long),
                ("usec", ctypes.c_long), ("tick", ctypes.c_long),
                ("ppsfreq", ctypes.c_long), ("jitter", ctypes.c_long),
                ("shift", ctypes.c_int), ("stabil", ctypes.c_long),
                ("jitcnt", ctypes.c_long), ("calcnt", ctypes.c_long),
                ("errcnt", ctypes.c_long), ("stbcnt", ctypes.c_long),
                ("tai", ctypes.c_int), ("padding", ctypes.c_int * 11)]


def clock():
    if ctypes.sizeof(ctypes.c_long) != 8:
        raise QuorumError("CLOCK_ABI_UNSUPPORTED")
    value = Timex()
    rc = ctypes.CDLL(None, use_errno=True).adjtimex(ctypes.byref(value))
    error = max(value.maxerror, value.esterror) / 1_000_000
    if rc < 0 or rc == 5 or value.status & 0x40 or not 0 <= error <= CLOCK_BOUND:
        raise QuorumError("CLOCK_UNSAFE")
    return {"wall": time.time(), "boot": time.clock_gettime(time.CLOCK_BOOTTIME),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            "error_bound": error}


def electorate(config):
    if config.get("schema") != "bh/cluster-quorum/v1":
        raise QuorumError("ELECTORATE_SCHEMA")
    voters = config.get("voters", [])
    ids = [v.get("id") for v in voters]
    if len(ids) != 3 or len(set(ids)) != 3 or "node-a" in ids:
        raise QuorumError("ELECTORATE_THREE_ALWAYS_ON")
    if set(ids) not in ({"node-b", "node-c", "LCC"}, {"node-b", "node-c", "node-x"}):
        raise QuorumError("ELECTORATE_OWNER_DIRECTIVE")
    for v in voters:
        if not NAME.fullmatch(v["id"]) or not NAME.fullmatch(v.get("ssh", "")):
            raise QuorumError("VOTER_ROUTE")
        root = v.get("work_root", "")
        if not root.startswith("/") or ".." in Path(root).parts:
            raise QuorumError("VOTER_WORK_ROOT")
    return voters


def vote(config, request):
    voters = electorate(config)
    if node() not in {v["id"].lower() for v in voters}:
        raise QuorumError("NOT_VOTER")
    if request.get("electorate_sha256") != digest(config):
        raise QuorumError("ELECTORATE_MISMATCH")
    op = request.get("op")
    if op not in {"observe", "acquire", "renew"}:
        raise QuorumError("VOTE_OPERATION")
    root = local_root()
    with locked(root / "voter.lock"):
        now = clock()
        path = root / "voter.json"
        old = load(path) if path.exists() else None
        if old and old["electorate_sha256"] != digest(config):
            raise QuorumError("ELECTORATE_CHANGE_REQUIRES_JOINT_MAJORITY")
        if old:
            prior = old["clock"]
            # CLOCK_BOOTTIME counts suspend. A reboot cannot reset an outstanding
            # vote's wall deadline; time stepping/rate disagreement blocks writes.
            if prior["boot_id"] == now["boot_id"]:
                delta = (now["wall"] - prior["wall"]) - (now["boot"] - prior["boot"])
                if abs(delta) > 0.25:
                    raise QuorumError("CLOCK_STEP_DETECTED")
            elif now["wall"] < prior["wall"]:
                raise QuorumError("CLOCK_REBOOT_REGRESSION")
        if op == "observe":
            return {"voter": node(), "record": old, "clock": now,
                    "electorate_sha256": digest(config)}
        term = request.get("term")
        holder = request.get("holder", "")
        if type(term) is not int or term < 1 or not NAME.fullmatch(holder):
            raise QuorumError("TERM_HOLDER")
        if old:
            active = now["wall"] < old["lease_until"] + 2 * CLOCK_BOUND
            same = (term, holder) == (old["term"], old["holder"])
            if term < old["term"] or (term == old["term"] and not same):
                raise QuorumError("TERM_FENCED")
            if op == "renew":
                if not same or now["wall"] >= old["lease_until"] - STOP_MARGIN:
                    raise QuorumError("RENEW_EXPIRED_OR_NOT_HOLDER")
            elif term <= old["term"] or active:
                # Higher terms do NOT revoke active leases, even for same holder.
                raise QuorumError("ACTIVE_LEASE_OR_TERM_REUSE")
        elif op == "renew":
            raise QuorumError("NO_PRIOR_VOTE")
        record = {"schema": "bh/cluster-vote/v1", "term": term, "holder": holder,
                  "lease_until": now["wall"] + TTL, "clock": now,
                  "electorate_sha256": digest(config)}
        atomic(path, record)
        return {"voter": node(), "record": record, "clock": now,
                "electorate_sha256": digest(config)}


def call_voter(work, config, voter, request):
    before = clock()
    if voter["id"].lower() == node():
        result = vote(config, request)
    else:
        runtime = Path(voter.get("runtime_root", Path(voter["work_root"]) / ".bh/scripts/bh-engine"))
        program = str(runtime / "cluster-primary.py")
        config_path = str(runtime / "cluster-quorum.json") if voter.get("runtime_root") else str(Path(voter["work_root"]) / ".bh/config/cluster-quorum.json")
        argv = ["python3", "-B", program, "--config", config_path, "voter"]
        cp = subprocess.run(["bash", str(Path(work) / ".bh/scripts/bh-ssh.sh"), "ssh", "-o", "BatchMode=yes", "-o",
                             "ConnectTimeout=1", "-o", "StrictHostKeyChecking=yes",
                             voter["ssh"], shlex.join(argv)], input=encode(request),
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            timeout=RPC_TIMEOUT, check=False)
        if cp.returncode or len(cp.stdout) > 65536:
            raise QuorumError("VOTER_UNAVAILABLE:" + voter["id"])
        result = json.loads(cp.stdout)
    after = clock()
    elapsed = after["boot"] - before["boot"]
    if elapsed > RPC_TIMEOUT or abs((after["wall"] - before["wall"]) - elapsed) > 0.25:
        raise QuorumError("RPC_CLOCK_OR_LATENCY")
    if result.get("voter", "").lower() != voter["id"].lower() or result.get("electorate_sha256") != digest(config):
        raise QuorumError("VOTER_IDENTITY")
    remote = result["clock"]["wall"]
    if not before["wall"] - CLOCK_BOUND <= remote <= after["wall"] + CLOCK_BOUND:
        raise QuorumError("VOTER_CLOCK_SKEW")
    return result


def collect(work, config, request):
    voters = electorate(config)
    def one(v):
        try:
            return call_voter(work, config, v, request)
        except (OSError, ValueError, KeyError, QuorumError, subprocess.TimeoutExpired) as exc:
            return {"voter": v["id"], "refused": type(exc).__name__ + ":" + str(exc)[:120]}
    with ThreadPoolExecutor(max_workers=len(voters)) as pool:
        return list(pool.map(one, voters))


def pointer_path(work):
    return Path(work) / ".bh/Thread/.cluster/PRIMARY.json"


def validate_pointer(pointer, config=None):
    if not isinstance(pointer, dict) or pointer.get("schema") not in {
            "bh/cluster-primary/v1", SCHEMA}:
        raise QuorumError("PRIMARY_SCHEMA")
    if (type(pointer.get("term")) is not int or pointer["term"] < 1
            or not isinstance(pointer.get("primary"), str)
            or not NAME.fullmatch(pointer["primary"])):
        raise QuorumError("TERM_HOLDER")
    if pointer["schema"] == SCHEMA:
        deadline = pointer.get("lease_until")
        if (type(deadline) not in (int, float) or not math.isfinite(deadline)
                or deadline <= 0):
            raise QuorumError("PRIMARY_DEADLINE")
        if config is not None and pointer.get("electorate_sha256") != digest(config):
            raise QuorumError("ELECTORATE_MISMATCH")
    return pointer


def config_for(work):
    config = load(Path(work) / ".bh/config/cluster-quorum.json")
    electorate(config)
    return config


def confirm(work, config, term, holder):
    rows = collect(work, config, {"op": "observe", "electorate_sha256": digest(config)})
    deadlines = []
    for row in rows:
        record = row.get("record") or {}
        if (record.get("term"), record.get("holder")) == (term, holder):
            deadline = record["lease_until"] - STOP_MARGIN
            if math.isfinite(deadline) and time.time() < deadline:
                deadlines.append(deadline)
    majority = len(electorate(config)) // 2 + 1
    if len(deadlines) < majority:
        raise QuorumError("NO_LIVE_MAJORITY:" + json.dumps(rows, separators=(",", ":")))
    return sorted(deadlines, reverse=True)[majority - 1]


def require_primary(work, *, term, holder, local_holder=True):
    if type(term) is not int or term < 1 or not isinstance(holder, str) or not NAME.fullmatch(holder):
        raise QuorumError("TERM_HOLDER")
    config = config_for(work)
    with locked(local_root() / "fence.lock"):
        pointer = validate_pointer(load(pointer_path(work)), config)
        path = local_root() / "max-seen.json"
        prior = load(path) if path.exists() else {"term": 0}
        # Seeing a newer PRIMARY fences this node even when it is not its holder.
        # A later stale Syncthing snapshot/legacy rollback cannot restore writes.
        seen_term, seen_holder = pointer.get("term", 0), pointer.get("primary")
        if seen_term > prior["term"] or (pointer.get("schema") == SCHEMA and not prior.get("quorum_selected")):
            prior = {"term": max(seen_term, prior["term"]), "holder": seen_holder,
                     "quorum_selected": pointer.get("schema") == SCHEMA or prior.get("quorum_selected", False)}
            atomic(path, prior)
        if term < prior["term"] or (term == prior["term"] and prior.get("holder") != holder):
            raise QuorumError("LOCAL_TERM_FENCED")
        if pointer.get("schema") != SCHEMA or pointer.get("electorate_sha256") != digest(config):
            raise QuorumError("QUORUM_NOT_SELECTED")
        if (pointer.get("term"), pointer.get("primary")) != (term, holder):
            raise QuorumError("PRIMARY_CHANGED")
        if local_holder and holder != node():
            raise QuorumError("LOCAL_HOLDER_REQUIRED")
        deadline = confirm(work, config, term, holder)
        clock()
        if time.time() >= deadline:
            raise QuorumError("LEASE_EXPIRED")
        return {"term": term, "holder": holder, "lease_until": deadline,
                "mode": "QUORUM", "electorate_sha256": digest(config)}


class WriteToken:
    def __init__(self, work, term, holder, *, local_holder=True):
        self.work, self.term, self.holder = Path(work), term, holder
        self.local_holder = local_holder
        self.mode = "QUORUM"
        now = clock()
        self.boot_id = now["boot_id"]
        self.sample = now
        self.stop_boot = None
        self.check()

    def check(self):
        now = clock()
        if self.boot_id != now["boot_id"] or (
                self.stop_boot is not None and now["boot"] >= self.stop_boot):
            raise QuorumError("LEASE_EXPIRED")
        delta = (now["wall"] - self.sample["wall"]) - (now["boot"] - self.sample["boot"])
        if abs(delta) > 0.25:
            raise QuorumError("CLOCK_STEP_DETECTED")
        result = require_primary(self.work, term=self.term, holder=self.holder,
                                 local_holder=self.local_holder)
        if self.stop_boot is not None and clock()["boot"] >= self.stop_boot:
            raise QuorumError("LEASE_EXPIRED")
        # A confirmed same-term majority renewal may extend this token. Wall
        # regression cannot extend it: compare against CLOCK_BOOTTIME first.
        self.stop_boot = now["boot"] + max(0.0, result["lease_until"] - now["wall"])
        self.sample = now
        if clock()["boot"] >= self.stop_boot:
            raise QuorumError("LEASE_EXPIRED")
        return result


@contextlib.contextmanager
def primary_write(work, *, term=None, holder=None):
    """Strict token only: legacy PRIMARY is NOT an admission token.

    Legacy callers must explicitly decide not to activate this source until the
    owner selects v2. Never cache a token; check immediately before each bounded
    actuator/transaction commit. This cannot fence an unmodified remote sink.
    """
    pointer = validate_pointer(load(pointer_path(work)))
    if pointer.get("schema") != SCHEMA:
        raise QuorumError("QUORUM_NOT_SELECTED")
    yield WriteToken(work, pointer["term"] if term is None else term,
                     pointer["primary"] if holder is None else holder)


def bind_selected_write(work):
    """Bind at new-operation admission; None explicitly means PRE-CUTOVER.

    No legacy lease/token is invented. After a node has observed v2, a rollback
    to v1 fails closed. Long-running operations retain the bound term and check
    again at each actual new launch/commit; never silently rebind stale work.
    """
    pointer = validate_pointer(load(pointer_path(work)))
    if pointer.get("schema") == "bh/cluster-primary/v1":
        path = local_root() / "max-seen.json"
        if path.exists() and load(path).get("quorum_selected"):
            raise QuorumError("QUORUM_DOWNGRADE_REFUSED")
        return None
    if pointer.get("schema") != SCHEMA:
        raise QuorumError("PRIMARY_SCHEMA")
    return WriteToken(work, pointer["term"], pointer["primary"])


def bind_sink_write(work, *, term, holder):
    """Validate a carried term at a non-primary actuator; never rebind it.

    Authenticated transport carries identity, not authority. The sink still
    checks the sole pointer, live majority and persisted node-local maximum.
    """
    return WriteToken(work, term, holder, local_holder=False)


def acquire(work, *, expected_sha256, holder, renew=False):
    if holder != node():
        raise QuorumError("LOCAL_CANDIDATE_REQUIRED")
    config = config_for(work)
    path = pointer_path(work)
    # Local lock also serializes renew and acquire across restarted processes.
    with locked(local_root() / "candidate.lock"):
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise QuorumError("PRIMARY_CAS")
        previous = validate_pointer(json.loads(raw), config)
        selected = previous.get("schema") == SCHEMA
        if selected and previous.get("electorate_sha256") != digest(config):
            raise QuorumError("ELECTORATE_CHANGE_REQUIRES_JOINT_MAJORITY")
        if renew:
            if not selected or previous.get("primary") != holder:
                raise QuorumError("RENEW_NOT_PRIMARY")
            term = previous["term"]
        else:
            observed = collect(work, config, {"op": "observe", "electorate_sha256": digest(config)})
            available = [r for r in observed if "refused" not in r]
            if len(available) < len(electorate(config)) // 2 + 1:
                raise QuorumError("NO_MAJORITY_BEFORE_ACQUIRE:" + json.dumps(observed))
            term = max([previous["term"]] + [(r.get("record") or {}).get("term", 0) for r in available]) + 1
        rows = collect(work, config, {"op": "renew" if renew else "acquire", "term": term,
                                    "holder": holder, "electorate_sha256": digest(config)})
        # Never rollback partial grants: UNKNOWN and minority grants expire in place.
        deadline = confirm(work, config, term, holder)
        if hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha256:
            raise QuorumError("PRIMARY_CHANGED_AFTER_VOTES")
        if time.time() >= deadline:
            raise QuorumError("LEASE_EXPIRED_BEFORE_PUBLISH")
        current = {**previous, "schema": SCHEMA, "primary": holder, "term": term,
                   "electorate_sha256": digest(config), "lease_until": deadline,
                   "elected_by": "PO94dc majority persisted voter leases",
                   "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        atomic(path, current)
        return {"state": "RENEWED" if renew else "ACQUIRED", "primary": current, "votes": rows}


def tick(work):
    """Existing bh.cron owns cadence. No implicit activation from legacy v1."""
    raw = pointer_path(work).read_bytes()
    pointer = validate_pointer(json.loads(raw))
    if pointer.get("schema") != SCHEMA:
        return {"state": "QUORUM_NOT_SELECTED", "mutated_primary": False}
    clock()
    holder = pointer["primary"]
    if holder != node() and time.time() <= pointer["lease_until"] + STOP_MARGIN:
        return {"state": "OTHER_HOLDER_LEASE", "mutated_primary": False}
    return acquire(work, expected_sha256=hashlib.sha256(raw).hexdigest(),
                   holder=node(), renew=holder == node()
                   and time.time() < pointer["lease_until"])
