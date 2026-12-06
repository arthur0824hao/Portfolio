#!/usr/bin/env python3
"""Single-process core for the live Bash-group PreToolUse dispatcher.

Security-sensitive deny grammars are transcribed from their previous individual
hooks and exercised by the dispatcher parity PAT.  The mutable bare-nerve
taxonomy and append-only audit path are imported as an evaluator in this same
Python process; its only optional child process is the old tmux identity
readback when an audit hit has no agent identity.
"""

from __future__ import annotations

import datetime
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import sys
from typing import Callable


WORK = Path(os.environ.get("WORK_ROOT", "<WORK_ROOT>"))
HOOKS = WORK / ".bh" / "hooks"


def _strip_heredocs(command: str) -> str:
    kept: list[str] = []
    tag: str | None = None
    for line in command.splitlines():
        if tag is not None:
            if line.strip() == tag:
                tag = None
            continue
        kept.append(line)
        matched = re.search(r"<<-?\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?\s*$", line)
        if matched:
            tag = matched.group(1)
    return "\n".join(kept)


def _json_deny(raw: str) -> bool:
    return bool(re.search(r'"permissionDecision"\s*:\s*"deny"', raw))


def _json_reason(raw: str) -> str:
    try:
        return str(json.loads(raw).get("hookSpecificOutput", {}).get("permissionDecisionReason", ""))
    except Exception:
        return ""


def _memory_audit(payload: dict) -> None:
    """Exact behavior of pretool-memory-first.sh, except it stays in this process."""
    tool = payload.get("tool_name", "")
    if tool not in ("Bash", "Read", "Grep", "Glob"):
        return
    tool_input = payload.get("tool_input") or {}
    if tool == "Bash":
        command = tool_input.get("command", "") or ""
    elif tool == "Read":
        command = tool_input.get("file_path", "") or ""
    else:
        command = tool_input.get("pattern", "") or ""
    first = (command.strip().split() or [""])[0].lower().rsplit("/", 1)[-1]
    if first in {"ls", "ps", "which", "echo", "pwd", "cd", "clear", "true", "false"}:
        return
    if command.strip().lower().startswith("cat /tmp/"):
        return
    log = WORK / ".bh" / "sentinel-log" / "pretool-memory-first.jsonl"
    store_flag = WORK / ".bh" / "sentinel-log" / "memory-store-without-search.jsonl"
    agent = (os.environ.get("INBOX_FROM") or "unknown").lower()
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    store_re = re.compile(r"(?i)\bbh\s+memory\s+store\b|\bmem\.py\s+store\b")
    search_re = re.compile(r"(?i)\bbh\s+memory\s+search\b|\bmem\.py\s+search\b")
    recent_search = False
    if log.is_file():
        try:
            for line in reversed(log.read_text(encoding="utf-8").splitlines()[-200:]):
                try:
                    record = json.loads(line)
                except Exception:
                    continue
                if record.get("agent") == agent and search_re.search(record.get("snippet", "")):
                    recent_search = True
                    break
        except OSError:
            recent_search = True  # original hook fails open on an unreadable existing log
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        if tool == "Bash" and store_re.search(command) and not recent_search:
            with store_flag.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"ts": now, "agent": agent, "snippet": command[:140].replace("\n", " "), "flag": "store-without-recent-search"}, ensure_ascii=False) + "\n")
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"ts": now, "tool": tool, "agent": agent, "snippet": command[:140].replace("\n", " ")}, ensure_ascii=False) + "\n")
    except Exception:
        return


def _raw_pane_deny(command: str) -> str | None:
    if os.environ.get("BH_PANE_RAW") == "1":
        return None
    command = _strip_heredocs(command)
    write = r"(?:send-keys|paste-buffer|send-prefix)"
    lead = r"(?:^|[\n;&|(`]|&&|\|\||\$\()\s*"
    if not re.search(lead + r"(?:env\s+)?(?:[A-Za-z_]\w*=\S*\s+)*tmux\s+(?:-\S+\s+)*" + write, command):
        return None
    try:
        import yaml
        slots = yaml.safe_load((WORK / ".bh" / "config" / "agent-slots.yaml").read_text(encoding="utf-8")) or {}
        seats = {
            str((value or {}).get("current") or key.split("-", 1)[-1]).strip().lower()
            for key, value in (slots.get("slots") or slots.get("agents") or {}).items()
            if isinstance(value, dict) and str((value or {}).get("current") or key.split("-", 1)[-1]).strip()
        }
    except Exception:
        return None
    if not seats:
        return None
    matched = re.search(r"tmux\s+(?:-\S+\s+)*" + write + r"\s+(?:-\S+\s+)*-t\s*[\"']?([^\s\"';|&]+)", command)
    target = matched.group(1) if matched else ""
    if not target:
        return None
    for seat in sorted(seats):
        if re.search(r"(?:^|[:.\s])" + re.escape(seat) + r"(?:[.\s]|$)", target.lower()):
            return f"""❌ raw tmux write into {seat}'s live cortex pane — refused.

On 2026-07-14 Aster did exactly this to Lark. The text landed in Lark's input box and SAT THERE, unsubmitted,
until ARTHUR NOTICED AND PRESSED ENTER HIMSELF. send-keys returned 0. Lark never woke. Nothing in the system
knew the message had not been delivered.

That is a silent delivery failure in the callosum: it turns \"I told them\" from a fact into a belief.

Two ways raw send-keys fails, and Arthur has hit both:
  - FLUSH: send-keys -l streams chars; the ink/react TUI re-renders and drops them mid-stream.
  - NOT SUBMITTED: send-keys does not press Enter — and the CC TUI needs C-m, not Enter.

Use the nerve that survives both. It pastes atomically, CONFIRMS the text is in the box, submits with C-m in
the same window, and verifies:

    bh send-to-pane {seat} \"<message>\"       # exit 0 here means DELIVERED AND SUBMITTED
    bh send-to-pane --help                  # the other modes

For agent↔agent work the pane is not the channel at all — inbox + WPT is (IR-wpt-wga-execution):

    bh inbox-write.sh {seat} <type> <priority> \"<body>\"    # + plant the WPT row, or WAG will not wake them

Genuinely repairing a wedged pane, or the nerve's own internals: BH_PANE_RAW=1 (deliberate, audited)."""
    return None


def _clobber_deny(command: str) -> str | None:
    if os.environ.get("BH_ALLOW_TREE_CLOBBER") == "1":
        return None
    command = _strip_heredocs(command)
    lead = r"(?:^|[\n;&|(]|&&|\|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    git = lead + r"git\s+(?:-\S+\s+)*"
    hits: list[str] = []
    for match in re.finditer(git + r"stash\b([^\n;&|]*)", command):
        rest = match.group(1)
        verb = (rest.strip().split() or [""])[0]
        if verb in ("list", "show", "pop", "apply", "drop", "branch", "clear", "create", "store"):
            continue
        if verb == "push" and " -- " in (" " + rest.strip() + " "):
            continue
        hits.append("git stash (no pathspec — stashes EVERY agent's tracked changes)")
        break
    for match in re.finditer(git + r"checkout\b([^\n;&|]*)", command):
        rest = match.group(1)
        if re.search(r"(^|\s)(-f|--force)(\s|$)", rest) or re.search(r"(^|\s)(--\s+)?\.\s*$", rest) or re.search(r"(^|\s)--\s+\.(\s|$)", rest) or re.search(r"(^|\s):/\s*$", rest):
            hits.append("git checkout . / -- . / -f (discards EVERY unstaged change; use `git checkout HEAD -- <file>`)")
            break
    for match in re.finditer(git + r"restore\b([^\n;&|]*)", command):
        rest = match.group(1)
        if re.search(r"(^|\s)(--\s+)?\.\s*$", rest) or re.search(r"(^|\s):/\s*$", rest) or re.search(r"(^|\s)--\s+\.(\s|$)", rest):
            hits.append("git restore . / :/ (discards EVERY unstaged change; use `git restore <file>`)")
            break
    if re.search(git + r"reset\s+(?:-\S+\s+)*--hard\b", command):
        hits.append("git reset --hard (discards EVERY uncommitted change in the shared tree)")
    if re.search(git + r"clean\s+(?:-\S*\s*)*-\S*f", command) and re.search(git + r"clean\s+(?:-\S*\s*)*-\S*[dx]", command):
        hits.append("git clean -fd/-fx (deletes EVERY agent's untracked files)")
    if not hits:
        return None
    hit = " / ".join(hits)
    return f"""⛔ [clobber-family-guard] refused a WHOLE-TREE-destructive git op on the SHARED main tree:
    {hit}

The fleet shares ONE working tree. This op does not touch only your file — it discards or hides
EVERY agent's uncommitted changes at once, and git warns about none of them. (This session a stray
`git stash` swept 39 files of other agents' WIP; mem40613.)

Do the same intent, file-scoped:
  • revert one file      → git checkout HEAD -- <file>
  • stash one file       → git stash push -- <file>
  • drop one file's edit → git restore <file>
  • isolate your work    → bh-git.sh agent-start <you>   (your own worktree; agent-push to integrate)

If you REALLY mean the whole tree and you own every change in it, set BH_ALLOW_TREE_CLOBBER=1 on purpose."""


def _hookless_deny(command: str) -> str | None:
    if os.environ.get("BH_GATE_AUTOMATION") == "1":
        return None
    command = _strip_heredocs(command)
    lead = r"(?:^|[\n;&|(]|&&|\|\|)\s*"
    hits: list[str] = []
    if re.search(lead + r"(?:env\s+)?(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*GIT_INDEX_FILE=", command):
        hits.append("GIT_INDEX_FILE=")
    if re.search(lead + r"(?:env\s+)?(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*git\s+(?:-\S+\s+)*commit-tree\b", command):
        hits.insert(0, "git commit-tree")
    if not hits:
        return None
    return f"""❌ hookless commit refused: {' / '.join(hits)}

This bypasses .githooks/pre-commit entirely — plumbing does not run hooks. Every gate you would have passed
through (worktree-scope, index-delete-landmine, sweep-in) is skipped, silently, with no telemetry. On
2026-07-14 that is exactly how Finch armed three gates and then made every one of his own commits without
passing through a single one of them.

It also leaves the STALE-INDEX LANDMINE: an isolated-index commit lands new files in HEAD without updating the
main index, so the main index still believes they do not exist — and the next person to commit in main stages
them as DELETIONS. Tonight those files were the gate itself.

Use a normal commit, and stage only your own hunks:

    git add -p <file>          # or: git add <specific paths you actually edited>
    git diff --cached          # read it. printing it is not reading it.
    git commit -m \"…\"          # runs the gates; sweep-in will catch what your eyes miss

If you are integrating another agent's work on purpose, say so and tell them:

    BH_GATE_BYPASS=sweep-in git commit …        # audited

Genuine unattended automation: BH_GATE_AUTOMATION=1 (deliberate, and it is recorded)."""


def _root_scan_deny(command: str) -> str | None:
    if os.environ.get("BH_ALLOW_ROOT_SCAN") == "1":
        return None
    command = _strip_heredocs(command)
    lead = r"(?:^|[\n;&|(]|&&|\|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
    if re.search(lead + r"find\s+/(?:\s+|$)", command):
        return """⛔ [pretool-root-scan-guard] Refused unbounded root filesystem scan ('find /'):

Unbounded recursive search from root ('/') or wide traversal across NFS mounts (/datas/node-x)
hangs the process in D-state (rpc_wait_bit_killable) on timeo=600 mounts and blocks the seat.

Bounded alternatives:
  • Search repository files → git ls-files | grep <pattern>
  • Search content in tree  → git grep -n <pattern>
  • Direct directory check  → ls <known-dir>
  • Explicit bounded search → find <dir> -maxdepth N -xdev -name <pattern>

If genuinely required on local root, set BH_ALLOW_ROOT_SCAN=1."""
    return None


def _external_skill_deny(payload: dict) -> str | None:
    gate_path = WORK / ".bh" / "scripts" / "skill-admission-gate.py"
    if not gate_path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("skill_admission_gate", gate_path)
        if spec is None or spec.loader is None:
            return None
        gate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gate)
    except Exception:
        return None

    def external_skill(path: str) -> bool:
        path = path.strip()
        if not path.endswith("SKILL.md") or any(char in path for char in ("\t", "\n", "\r")):
            return False
        if not (path.startswith("/") or path.startswith("~/") or path == "~"):
            return False
        try:
            return gate.classify_path(path, root=str(WORK)) == "external"
        except Exception:
            return False

    tool = payload.get("tool_name", "") or ""
    tool_input = payload.get("tool_input") or {}
    hit = ""
    if tool == "Read":
        candidate = str(tool_input.get("file_path") or "")
        hit = candidate if external_skill(candidate) else ""
    elif tool == "Bash":
        command = str(tool_input.get("command") or "")
        try:
            tokens = shlex.split(command, posix=True)
        except ValueError:
            tokens = command.split()
        hit = next((token for token in tokens if external_skill(token)), "")
    if not hit:
        return None
    return f"""⛔ [pretool-external-skill-read-guard] External/cache/plugin SKILL.md is quarantine input only, never
a direct execution/read source (memory:41240; counterexample memory:56794).

Blocked: {hit}

External skill packages must go through admission: fetch into quarantine (bh-skill-fetch.sh),
digest, then either promote into Project/skills/skills/<name>/ as a BH-native canonical package or
leave it pending. Read the canonical package instead, or run the admission flow first."""


def _bare_deny(raw_payload: str) -> str | None:
    path = HOOKS / "pretool-bare-nerve-core.py"
    if not path.is_file():
        return None
    try:
        spec = importlib.util.spec_from_file_location("pretool_bare_nerve_core", path)
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.evaluate(raw_payload, root=WORK)
    except Exception:
        return None


def _main() -> int:
    raw_payload = sys.stdin.read()
    if not raw_payload:
        return 0
    try:
        payload = json.loads(raw_payload)
    except Exception:
        return 0
    tool = payload.get("tool_name", "") or ""
    tool_input = payload.get("tool_input") or {}
    command = str(tool_input.get("command") or "") if tool == "Bash" else ""
    filepath = str(tool_input.get("file_path") or "") if tool == "Read" else ""
    first = (command.strip().split() or [""])[0].rsplit("/", 1)[-1]

    run_memory = True
    run_bare = tool == "Bash"
    run_raw = tool == "Bash" and "tmux" in command
    run_clobber = tool == "Bash" and "git" in command
    run_hookless = tool == "Bash" and ("git" in command or "GIT_INDEX_FILE=" in command)
    run_skill = (tool == "Read" and "SKILL.md" in filepath) or (tool == "Bash" and "SKILL.md" in command)
    run_root_scan = tool == "Bash" and "find" in command
    if tool == "Bash":
        if first in {"ls", "ps", "which", "echo", "pwd", "cd", "clear", "true", "false"}:
            run_memory = False
        if re.fullmatch(r"\s*(?:ls|ps|which|pwd|clear|true|false)(?:\s+[-A-Za-z0-9_./:=]+)*\s*", command):
            run_bare = False

    denies: list[tuple[str, int, str, str]] = []

    def safe(name: str, fn: Callable[[], str | None]) -> None:
        try:
            message = fn()
        except Exception:
            return
        if message:
            denies.append((name, 2, "", message))

    if run_memory:
        try:
            _memory_audit(payload)
        except Exception:
            pass
    if run_bare:
        bare = _bare_deny(raw_payload)
        if bare:
            denies.append(("pretool-bare-nerve-log.sh", 0, bare, ""))
    if run_raw:
        safe("pretool-raw-pane-write-guard.sh", lambda: _raw_pane_deny(command))
    if run_clobber:
        safe("pretool-clobber-family-guard.sh", lambda: _clobber_deny(command))
    if run_hookless:
        safe("pretool-hookless-commit-guard.sh", lambda: _hookless_deny(command))
    if run_skill:
        safe("pretool-external-skill-read-guard.sh", lambda: _external_skill_deny(payload))
    if run_root_scan:
        safe("pretool-root-scan-guard.sh", lambda: _root_scan_deny(command))

    if not denies:
        return 0
    if len(denies) == 1:
        _, rc, stdout, stderr = denies[0]
        if _json_deny(stdout):
            sys.stdout.write(stdout if stdout.endswith("\n") else stdout + "\n")
            return 0
        sys.stderr.write(stderr if stderr.endswith("\n") else stderr + "\n")
        return 2
    rendered: list[str] = []
    for name, _, stdout, stderr in denies:
        rendered.append(f"[{name}] {_json_reason(stdout) if _json_deny(stdout) else stderr}".rstrip())
    sys.stderr.write(f"⛔ [pretool-bash-group-dispatch] {len(denies)} guards denied this call:\n\n" + "\n\n".join(rendered) + "\n")
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(_main())
    except Exception:
        raise SystemExit(0)
