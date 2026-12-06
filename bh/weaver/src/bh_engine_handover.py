#!/usr/bin/env python3
"""bh.cron -> Weaver standing handover (Arthur G23b=A, 2026-10-01; contract .bh/contracts/bh-job-table-v1.json).

Weaver (subPO-Goose, standing mode) becomes the single BH executor. Jobs move one at a time:

  bh-engine-active  --(subPO starts Weaver shadow)-->  weaver-shadow
  weaver-shadow     --(subPO NCS pass, receipt)---->  weaver-accepted       (derived: a valid receipt exists)
  weaver-accepted   --(bh engine handover --apply)->  bh-engine-disabled    (ledger entry; engine skips the job)

The only state bh-engine acts on is bh-engine-disabled, and only while it is *proven*: the ledger entry's
job_sha256 equals the job's current canonical sha AND the receipt copied into git validates for that exact
job + sha. Anything less (missing / edited / mismatched receipt, job edited after acceptance, unreadable
ledger) leaves the job running in bh-engine -- fail-closed toward "BH keeps executing it".

Files (all git-tracked so every host sees the same truth):
  .bh/config/bh-job-handover.yaml                        ledger (machine-written by the motor)
  .bh/config/bh-job-handover/receipts/<job>.<sha12>.json receipts bh/weaver-job-acceptance/v1 (copied in)
Receipt inbox the motor reads by default: $BH_WEAVER_ACCEPTANCE_DIR, else <vault>/Weaver/Receipts/bh-job-acceptance.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

CONTRACT = "bh/job-table/v1"
LEDGER_SCHEMA = "bh/job-handover-ledger/v1"
RECEIPT_SCHEMA = "bh/weaver-job-acceptance/v1"
LEDGER_REL = ".bh/config/bh-job-handover.yaml"
RECEIPTS_REL = ".bh/config/bh-job-handover/receipts"
VOLATILE_KEYS = ("status", "note")            # never part of the job identity
STATES = ("bh-engine-active", "weaver-shadow", "weaver-accepted", "bh-engine-disabled")
LEDGER_STATES = ("weaver-shadow", "bh-engine-disabled")
EXECUTORS = ("weaver",)
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
DEFAULT_INBOXES = ("~/Work/.bh/Weaver/Receipts/bh-job-acceptance",)
LEDGER_HEADER = (
    "# bh.cron -> Weaver handover ledger (bh/job-handover-ledger/v1). Machine-written by\n"
    "# `bh engine handover <job> --to weaver ...`; do not hand-edit. A job listed as bh-engine-disabled is\n"
    "# skipped by bh-engine only while its receipt validates for the job's current canonical sha.\n"
    "# Contract: .bh/contracts/bh-job-table-v1.json / .md\n")


def utc_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_job_sha(raw: dict) -> str:
    """sha256 of the job mapping as authored, minus status/note, as sorted compact JSON (contract §job_sha256)."""
    body = {k: v for k, v in raw.items() if k not in VOLATILE_KEYS}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def raw_jobs(work: Path, cron_dir: Path | None = None) -> dict[str, dict]:
    """name -> authored mapping (+ '_source' file name) for every bh-cron.d entry; unreadable files are skipped."""
    out: dict[str, dict] = {}
    d = cron_dir or (Path(work) / ".bh/config/bh-cron.d")
    for path in sorted(d.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError):
            continue
        if isinstance(data, dict):
            data = data.get("jobs")
        for raw in data or []:
            if isinstance(raw, dict) and isinstance(raw.get("name"), str):
                out[raw["name"]] = {**raw, "_source": path.name}
    return out


def job_sha_of(raw: dict) -> str:
    return canonical_job_sha({k: v for k, v in raw.items() if k != "_source"})


def load_ledger(work: Path) -> dict:
    path = Path(work) / LEDGER_REL
    if not path.exists():
        return {"schema": LEDGER_SCHEMA, "jobs": {}}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict) or data.get("schema") != LEDGER_SCHEMA or not isinstance(data.get("jobs") or {}, dict):
        raise ValueError(f"{LEDGER_REL}: not a {LEDGER_SCHEMA} mapping")
    data["jobs"] = data.get("jobs") or {}
    return data


def write_ledger(work: Path, ledger: dict) -> None:
    path = Path(work) / LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    body = {"schema": LEDGER_SCHEMA, "jobs": dict(sorted((ledger.get("jobs") or {}).items()))}
    tmp.write_text(LEDGER_HEADER + yaml.safe_dump(body, sort_keys=False, allow_unicode=True), encoding="utf-8")
    os.replace(tmp, path)


def file_sha(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def validate_receipt(work: Path, job: str, raw: dict, receipt: object) -> list[str]:
    """Every reason the receipt does NOT accept this exact job + sha (empty list = valid). Fail-closed."""
    errs: list[str] = []
    if not isinstance(receipt, dict):
        return ["receipt is not a JSON object"]
    sha = job_sha_of(raw)
    if receipt.get("schema") != RECEIPT_SCHEMA:
        errs.append(f"schema {receipt.get('schema')!r} != {RECEIPT_SCHEMA}")
    if receipt.get("contract") != CONTRACT:
        errs.append(f"contract {receipt.get('contract')!r} != {CONTRACT}")
    if receipt.get("job") != job:
        errs.append(f"receipt job {receipt.get('job')!r} != {job}")
    if receipt.get("job_sha256") != sha:
        errs.append(f"receipt job_sha256 {str(receipt.get('job_sha256'))[:12]} != current {sha[:12]}")
    if receipt.get("verdict") != "ACCEPTED":
        errs.append(f"verdict {receipt.get('verdict')!r} != ACCEPTED")
    if receipt.get("executor") not in EXECUTORS:
        errs.append(f"executor {receipt.get('executor')!r} not in {EXECUTORS}")
    if not str(receipt.get("accepted_by") or "").strip():
        errs.append("accepted_by missing")
    if not str(receipt.get("accepted_at") or "").strip():
        errs.append("accepted_at missing")
    ncs = receipt.get("ncs")
    if not isinstance(ncs, dict):
        errs.append("ncs block missing")
    else:
        if ncs.get("rc") != 0 or ncs.get("verdict") != "PASS":
            errs.append(f"ncs not passing (rc={ncs.get('rc')!r} verdict={ncs.get('verdict')!r})")
        if not HEX64.fullmatch(str(ncs.get("sha256") or "")):
            errs.append("ncs.sha256 must be a sha256")
        if not str(ncs.get("path") or "").strip():
            errs.append("ncs.path missing")
        if raw.get("gate") == "gated":
            own = raw.get("ncs") or raw.get("pat")   # `pat` = legacy spelling of the job's NCS key
            if ncs.get("path") != own or ncs.get("sha256") != file_sha(Path(work) / str(own)):
                errs.append("gated job: ncs must be the job's own NCS file at its current sha256")
    shadow = receipt.get("shadow")
    if not isinstance(shadow, dict):
        errs.append("shadow block missing")
    else:
        if not isinstance(shadow.get("runs"), int) or shadow.get("runs") < 1:
            errs.append("shadow.runs must be >= 1")
        if shadow.get("divergences") != 0:
            errs.append(f"shadow.divergences {shadow.get('divergences')!r} != 0")
    weaver = receipt.get("weaver")
    if not isinstance(weaver, dict) or not str(weaver.get("run_id") or "").strip() \
            or not str(weaver.get("release") or "").strip():
        errs.append("weaver.{release,run_id} missing")
    return errs


def read_receipt(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"_unreadable": repr(exc)[:200]}


def receipt_rel(job: str, sha: str) -> str:
    return f"{RECEIPTS_REL}/{job}.{sha[:12]}.json"


def inbox_dirs() -> list[Path]:
    env = os.environ.get("BH_WEAVER_ACCEPTANCE_DIR")
    return [Path(env)] if env else [Path(p) for p in DEFAULT_INBOXES]


def find_inbox_receipt(job: str, sha: str) -> Path | None:
    for d in inbox_dirs():
        p = d / f"{job}.{sha[:12]}.json"
        if p.is_file():
            return p
    return None


def effective(work: Path, raws: dict[str, dict] | None = None, ledger: dict | None = None) -> dict[str, dict]:
    """name -> {state, reasons, job_sha256, receipt} for every authored job. Never raises."""
    work = Path(work)
    raws = raw_jobs(work) if raws is None else raws
    reasons_all: list[str] = []
    if ledger is None:
        try:
            ledger = load_ledger(work)
        except (OSError, ValueError, yaml.YAMLError) as exc:
            ledger, reasons_all = {"jobs": {}}, [f"ledger unreadable: {exc}"]
    out: dict[str, dict] = {}
    for name, raw in raws.items():
        sha = job_sha_of(raw)
        entry = (ledger.get("jobs") or {}).get(name) or {}
        st, why, rec = "bh-engine-active", list(reasons_all), None
        if entry.get("state") == "weaver-shadow":
            st = "weaver-shadow"
        elif entry.get("state") == "bh-engine-disabled":
            rec = entry.get("receipt")
            errs = []
            if entry.get("job_sha256") != sha:
                errs.append(f"job edited after handover (ledger {str(entry.get('job_sha256'))[:12]} != {sha[:12]})")
            if not rec:
                errs.append("ledger entry has no receipt")
            else:
                rpath = work / rec
                if entry.get("receipt_sha256") != file_sha(rpath):
                    errs.append("receipt file missing or changed since handover")
                errs += validate_receipt(work, name, raw, read_receipt(rpath))
            if errs:
                st, why = "bh-engine-active", why + ["handover-invalid: " + e for e in errs]
            else:
                st = "bh-engine-disabled"
        elif entry:
            why.append(f"unknown ledger state {entry.get('state')!r}")
        if st in ("bh-engine-active", "weaver-shadow"):
            inbox = find_inbox_receipt(name, sha)
            if inbox is not None and not validate_receipt(work, name, raw, read_receipt(inbox)):
                st, rec = "weaver-accepted", str(inbox)
        out[name] = {"state": st, "reasons": why, "job_sha256": sha, "receipt": rec,
                     "owner": raw.get("owner"), "hosts": raw.get("hosts"), "status": raw.get("status", "active"),
                     "source": raw.get("_source"), "ledger": entry or None}
    return out


class DisabledView:
    """Engine-side cache: job names bh-engine must skip because Weaver provably owns them."""

    def __init__(self, work: Path, cron_dir: Path | None = None):
        self.work = Path(work)
        self.cron_dir = cron_dir
        self.key = None
        self.names: frozenset[str] = frozenset()
        self.invalid: dict[str, list[str]] = {}

    def _key(self):
        parts = []
        for p in [self.work / LEDGER_REL, *sorted((self.cron_dir or self.work / ".bh/config/bh-cron.d").glob("*.yaml"))]:
            try:
                st = p.stat()
                parts.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                parts.append((str(p), None, None))
        for r in sorted((self.work / RECEIPTS_REL).glob("*.json")):
            try:
                st = r.stat()
                parts.append((str(r), st.st_mtime_ns, st.st_size))
            except OSError:
                parts.append((str(r), None, None))
        return tuple(parts)

    def refresh(self) -> frozenset[str]:
        key = self._key()
        if key == self.key:
            return self.names
        self.key = key
        if not (self.work / LEDGER_REL).exists():
            self.names, self.invalid = frozenset(), {}
            return self.names
        eff = effective(self.work, raw_jobs(self.work, self.cron_dir))
        self.names = frozenset(n for n, e in eff.items() if e["state"] == "bh-engine-disabled")
        self.invalid = {n: e["reasons"] for n, e in eff.items()
                        if any(r.startswith("handover-invalid") or r.startswith("ledger") for r in e["reasons"])}
        return self.names


# ---------------------------------------------------------------- motors
def handover(work: Path, job: str, to: str, stage: str, receipt: str | None, apply: bool, by: str) -> tuple[int, dict]:
    """stage shadow|disable|revert. disable copies the validated receipt into git and writes the ledger."""
    work = Path(work)
    if to not in EXECUTORS:
        return 2, {"state": "REFUSED", "reason": f"--to must be one of {EXECUTORS}"}
    raws = raw_jobs(work)
    raw = raws.get(job)
    if raw is None:
        return 2, {"state": "REFUSED", "reason": f"{job} is not an authored bh-cron.d job"}
    try:
        ledger = load_ledger(work)
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return 1, {"state": "REFUSED", "reason": f"ledger unreadable: {exc}"}
    sha = job_sha_of(raw)
    jobs = ledger.setdefault("jobs", {})
    base = {"job": job, "job_sha256": sha, "to": to, "stage": stage}
    if stage == "revert":
        if job not in jobs:
            return 0, {**base, "state": "NOOP", "reason": "no ledger entry (already bh-engine-active)"}
        if not apply:
            return 0, {**base, "state": "DRY-RUN", "would": f"remove ledger entry {jobs[job].get('state')}"}
        prior = jobs.pop(job)
        write_ledger(work, ledger)
        return 0, {**base, "state": "REVERTED", "prior": prior}
    if stage == "shadow":
        if (jobs.get(job) or {}).get("state") == "bh-engine-disabled":
            return 2, {**base, "state": "REFUSED", "reason": "already bh-engine-disabled; use --stage revert first"}
        entry = {"state": "weaver-shadow", "to": to, "job_sha256": sha, "at": utc_iso(), "by": by}
        if not apply:
            return 0, {**base, "state": "DRY-RUN", "would": entry}
        jobs[job] = entry
        write_ledger(work, ledger)
        return 0, {**base, "state": "RECORDED", "entry": entry}
    if stage != "disable":
        return 2, {**base, "state": "REFUSED", "reason": f"unknown stage {stage!r}"}
    src = Path(receipt) if receipt else find_inbox_receipt(job, sha)
    if src is None or not src.is_file():
        return 1, {**base, "state": "REFUSED", "reason": "no Weaver acceptance receipt for this exact job+sha",
                   "looked_in": [str(d / f'{job}.{sha[:12]}.json') for d in inbox_dirs()] if not receipt else [receipt]}
    errs = validate_receipt(work, job, raw, read_receipt(src))
    if errs:
        return 1, {**base, "state": "REFUSED", "receipt": str(src), "errors": errs}
    dst_rel = receipt_rel(job, sha)
    entry = {"state": "bh-engine-disabled", "to": to, "job_sha256": sha, "receipt": dst_rel,
             "receipt_sha256": file_sha(src), "at": utc_iso(), "by": by}
    if not apply:
        return 0, {**base, "state": "DRY-RUN", "receipt": str(src), "would": entry}
    dst = work / dst_rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src.resolve() != dst.resolve():
        shutil.copyfile(src, dst)
    if file_sha(dst) != entry["receipt_sha256"]:
        return 1, {**base, "state": "REFUSED", "reason": "receipt copy does not match the validated bytes"}
    jobs[job] = entry
    write_ledger(work, ledger)
    # read back through the same predicate the engine uses
    eff = effective(work).get(job) or {}
    if eff.get("state") != "bh-engine-disabled":
        jobs.pop(job, None)
        write_ledger(work, ledger)
        return 1, {**base, "state": "ROLLED-BACK", "reason": "read-back did not prove bh-engine-disabled",
                   "reasons": eff.get("reasons")}
    return 0, {**base, "state": "HANDED-OVER", "entry": entry,
               "next": f"commit {LEDGER_REL} + {dst_rel}; the running engine skips {job} within one tick"}
