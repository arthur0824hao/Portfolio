#!/usr/bin/env python3
"""Run trusted local GitHub workflow run: steps; never claim hosted equivalence.

Source lineage: BH historical blob 4fb673dc9dd6480e87547e459f80c5ec0deb0b57.
The local Linux subset supports literal env, bash/sh, defaults.run,
working-directory, and step timeouts. Runner labels must describe the actual
self-hosted OS/architecture; hosted images and custom capabilities are unsupported.
Unsupported execution semantics reject ALL selected workflows BEFORE any command
executes. uses: actions are named omissions, not passes. Each step's process group
is killed and reaped on every exit, including interruption; detached sessions are
outside this trusted-local executor's containment boundary.
Exit: 0 local steps passed; 1 failed; 2 invalid/unsupported; 3 incomplete.
Only run/verify execute commands. list and --help are read-only.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import json
import math
import os
from pathlib import Path
import platform
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_REPO = os.environ.get("WORK_ROOT", str(ROOT))


def load(path):
    import yaml
    with path.open(encoding="utf-8") as stream:
        doc = yaml.safe_load(stream)
    if not isinstance(doc, dict) or not isinstance(doc.get("jobs"), dict):
        raise ValueError(f"{path}: workflow requires jobs mapping")
    return doc


def literal_env(value):
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError("env must be a mapping")
    env = {}
    for key, val in value.items():
        if not isinstance(key, str) or not key or "=" in key or "\0" in key:
            raise ValueError("invalid env key")
        if not isinstance(val, (str, int, float, bool)):
            raise ValueError(f"nonliteral env value: {key}")
        text = str(val).lower() if isinstance(val, bool) else str(val)
        if "${{" in text or "\0" in text:
            raise ValueError(f"unsupported env expression: {key}")
        env[key] = text
    return env


def defaults(value):
    if value is None:
        return {}
    if not isinstance(value, dict) or set(value) - {"run"}:
        raise ValueError("unsupported defaults")
    run = value.get("run", {})
    if not isinstance(run, dict) or set(run) - {"shell", "working-directory"}:
        raise ValueError("unsupported defaults.run")
    return run


def validate_runner(value):
    if value is None:
        return  # No platform assertion: explicitly local execution.
    labels = [value] if isinstance(value, str) else value
    if not isinstance(labels, list) or not labels or any(not isinstance(x, str) for x in labels):
        raise ValueError("runs-on must be literal runner labels")
    os_label = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}.get(platform.system())
    arch_label = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64",
                  "arm64": "arm64", "armv7l": "arm"}.get(platform.machine().lower())
    established = {"self-hosted", os_label, arch_label} - {None}
    unknown = set(label.lower() for label in labels) - established
    if unknown:
        raise ValueError(f"runs-on capabilities not established locally: {sorted(unknown)}")


@contextmanager
def owned_step(argv, **kwargs):
    """Adopt and reap only this session's group, keeping its leader PID reserved."""
    if sys.platform != "linux":
        raise ValueError("local step process-group reaping requires Linux")
    libc = ctypes.CDLL(None, use_errno=True)
    previous_subreaper = ctypes.c_int()
    if libc.prctl(37, ctypes.byref(previous_subreaper), 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_GET_CHILD_SUBREAPER failed")
    if libc.prctl(36, 1, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER failed")
    signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
    handlers = {}
    process = None
    pending_signal = None

    def interrupt(signum, frame):
        nonlocal pending_signal
        if process is None:
            pending_signal = signum
        else:
            raise KeyboardInterrupt(f"interrupted by signal {signum}")

    try:
        for signum in signals:
            handlers[signum] = signal.signal(signum, interrupt)
        # Defer cancellation until Popen returns, without masking the child's signals.
        process = subprocess.Popen(argv, start_new_session=True, **kwargs)
        if pending_signal is not None:
            raise KeyboardInterrupt(f"interrupted by signal {pending_signal}")
        yield process
    finally:
        old_mask = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        try:
            if process is not None:
                # The unreaped leader pins this PGID even after its shell exits.
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                while True:
                    try:
                        os.waitpid(-process.pid, 0)
                    except ChildProcessError:
                        break
        finally:
            libc.prctl(36, previous_subreaper.value, 0, 0, 0)
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            signal.pthread_sigmask(signal.SIG_SETMASK, old_mask)


def wait_step(process, timeout):
    deadline = time.monotonic() + timeout
    while True:
        # WNOWAIT preserves the group leader until owned_step has killed children.
        result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if result is not None:
            return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 124
        time.sleep(min(0.05, remaining))


def plan(repo, path, only_job):
    doc = load(path)
    unsupported = set(doc) - {"name", "run-name", "on", True, "jobs", "env", "defaults", "permissions"}
    if unsupported:
        raise ValueError(f"{path.name}: unsupported workflow fields: {sorted(map(str, unsupported))}")
    jobs = doc["jobs"]
    if only_job and only_job not in jobs:
        raise ValueError(f"job not found: {only_job} in {path.name}")
    entries = []
    for job_name, job in jobs.items():
        if only_job and job_name != only_job:
            continue
        if not isinstance(job, dict):
            raise ValueError(f"invalid job {job_name}")
        unsupported = set(job) - {"name", "runs-on", "steps", "env", "defaults", "permissions"}
        if unsupported:
            raise ValueError(f"{job_name}: unsupported execution fields: {sorted(unsupported)}")
        # Matrix/context resolution is not available, even inside runs-on.
        if "${{" in json.dumps(job):
            raise ValueError(f"{job_name}: hosted expression context required")
        validate_runner(job.get("runs-on"))
        env = literal_env(doc.get("env")) | literal_env(job.get("env"))
        run_defaults = defaults(doc.get("defaults")) | defaults(job.get("defaults"))
        steps = job.get("steps")
        if not isinstance(steps, list) or not steps:
            raise ValueError(f"{job_name}: no executable steps")
        for index, step in enumerate(steps):
            if not isinstance(step, dict):
                raise ValueError(f"{job_name}[{index}]: invalid step")
            if "uses" in step and "run" not in step:
                entries.append({"job": job_name, "step": index, "label": step.get("name", step["uses"]),
                                "status": "SKIPPED", "reason": f"local runner does not execute uses: {step['uses']}"})
                continue
            unsupported = set(step) - {"name", "id", "run", "env", "shell", "working-directory", "timeout-minutes"}
            if unsupported or not isinstance(step.get("run"), str) or not step["run"].strip():
                raise ValueError(f"{job_name}[{index}]: unsupported or empty run step: {sorted(unsupported)}")
            shell = step.get("shell", run_defaults.get("shell", "bash"))
            if shell not in ("bash", "sh"):
                raise ValueError(f"{job_name}[{index}]: unsupported shell {shell}")
            directory = step.get("working-directory", run_defaults.get("working-directory", "."))
            if not isinstance(directory, str):
                raise ValueError("working-directory must be literal text")
            cwd = (repo / directory).resolve()
            if not cwd.is_relative_to(repo):
                raise ValueError(f"working-directory escapes repo: {directory}")
            timeout = step.get("timeout-minutes", 30)
            if (isinstance(timeout, bool) or not isinstance(timeout, (int, float))
                    or timeout <= 0 or (isinstance(timeout, float) and not math.isfinite(timeout))):
                raise ValueError("timeout-minutes must be finite and positive")
            entries.append({"job": job_name, "step": index, "label": step.get("name") or step["run"].splitlines()[0],
                            "status": "PLANNED", "command": step["run"], "shell": shell,
                            "cwd": str(cwd), "env": env | literal_env(step.get("env")), "timeout": timeout * 60})
    return {"workflow": path.name, "path": str(path), "steps": entries}


def execute(repo, runs):
    if os.environ.get("BH_ACTION_ACTIVE") == "1":
        raise ValueError("recursive action execution refused")
    failed = False
    with tempfile.TemporaryDirectory(prefix="bh-action-") as temp:
        env = dict(os.environ)
        env.update(RUNNER_TEMP=temp, RUNNER_WORKSPACE=str(repo.parent), GITHUB_WORKSPACE=str(repo),
                   RUNNER_OS=platform.system(), RUNNER_ARCH=platform.machine(), CI="true", BH_ACTION_LOCAL="1")
        for run in runs:
            for step in run["steps"]:
                if step["status"] != "PLANNED":
                    continue
                if failed:
                    step.update(status="NOT-RUN", reason="earlier local step failed")
                    continue
                argv = (["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c"]
                        if step["shell"] == "bash" else ["sh", "-e", "-c"])
                try:
                    with tempfile.TemporaryFile() as output:
                        with owned_step(argv + [step["command"]], cwd=step["cwd"],
                                        env=env | step["env"] | {"BH_ACTION_ACTIVE": "1"},
                                        stdout=output, stderr=subprocess.STDOUT) as process:
                            rc = wait_step(process, step["timeout"])
                        output.seek(0, os.SEEK_END)
                        output.seek(max(0, output.tell() - 2000))
                        tail = output.read().decode("utf-8", errors="replace")
                    step.update(status="PASS" if rc == 0 else "FAIL", rc=rc, tail=tail)
                except OSError as exc:
                    step.update(status="FAIL", rc=127, tail=str(exc))
                failed = step["status"] == "FAIL"
    return 1 if failed else 3 if any(s["status"] == "SKIPPED" for r in runs for s in r["steps"]) else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("list", "run", "verify"))
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--workflow", help="exact workflow filename (with or without extension)")
    parser.add_argument("--job")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    repo = Path(args.repo).expanduser().resolve()
    try:
        paths = sorted((repo / ".github/workflows").glob("*.y*ml"))
        paths = [p for p in paths if p.suffix in (".yml", ".yaml")]
        if args.workflow:
            paths = [p for p in paths if args.workflow in (p.name, p.stem)]
        if not paths:
            raise ValueError("no matching workflows; nothing was executed")
        runs = [plan(repo, path, args.job) for path in paths]
        rc = 0 if args.mode == "list" else execute(repo, runs)
        result = {"local_only": True, "python": sys.version.split()[0], "returncode": rc, "workflows": runs}
    except (OSError, ValueError, ImportError) as exc:
        result, rc = {"error": str(exc), "local_only": True, "returncode": 2}, 2
    except Exception as exc:
        # YAML parser failures are still machine-readable invalid input, not a green run.
        result, rc = {"error": str(exc), "local_only": True, "returncode": 2}, 2
    except KeyboardInterrupt as exc:
        result, rc = {"error": str(exc) or "interrupted", "local_only": True, "returncode": 130}, 130
    # Environment values may contain credentials; never serialize them in receipts.
    for run in result.get("workflows", []):
        for step in run["steps"]:
            step.pop("env", None)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif result.get("error"):
        print(result["error"], file=sys.stderr)
    else:
        for run in result["workflows"]:
            print(run["workflow"])
            for step in run["steps"]:
                print(f"  {step['status']} {step['job']}[{step['step']}] {step['label']}")
                if step.get("reason") or step.get("tail"):
                    print(step.get("reason") or step["tail"])
        print(f"local-only rc={rc}; skipped actions are NOT passes; hosted equivalence is not claimed")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
