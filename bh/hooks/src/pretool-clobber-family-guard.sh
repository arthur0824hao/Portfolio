#!/usr/bin/env bash
# pretool-clobber-family-guard.sh — refuse WHOLE-TREE-destructive git ops that clobber concurrent
# uncommitted work on the shared main tree.
#
# ★WHY (Finch, 2026-07-16). This session a bare `git stash` (meant to check HEAD) silently swept EVERY
# tracked-modified file in the shared tree — 39 files of other agents' in-flight ICD/answer/note WIP — into
# a stash. Caught only by luck + immediate `git stash pop`. The existing pretool-hookless-commit-guard
# EXPLICITLY does not cover this ("WHAT IS NOT: git add -p, worktrees, stashes, --no-verify"). Nothing did.
# The clobber family — `git stash` (no pathspec), `git checkout .`/`-- .`/`-f`, `git restore .`/`:/`,
# `git reset --hard`, `git clean -fd` — all discard or hide EVERY agent's uncommitted changes at once, and
# git prints no warning about the ones that were not yours. reference_shared_fs_concurrent_edit_clobber +
# mem40613. This is the smoke alarm; the fleet shares one working tree.
#
# WHAT IS REFUSED: whole-tree stash / checkout-discard / restore-discard / reset --hard / clean -f.
# WHAT IS ALLOWED (file-scoped — the safe way to do the same intent):
#   git checkout HEAD -- <file>    git checkout <ref> -- <file>    git restore <file>
#   git stash push -- <file>       git checkout -b <branch>        git worktree ...
# Over-blocking costs one retyped, file-scoped command; under-blocking costs another agent's night of work.
#
# Escape hatch: set BH_ALLOW_TREE_CLOBBER=1 ON PURPOSE (e.g. a deliberate whole-tree reset you own). It is
# never set by the runtime — a bypass has to be a decision, not an accident. BH_ROUTED is NOT accepted here.
#
# Protocol: exit 0 = allow. exit 2 + stderr = deny (Claude Code surfaces stderr to the model as the reason).
set -uo pipefail

[ "${BH_ALLOW_TREE_CLOBBER:-}" = "1" ] && exit 0

payload="$(cat 2>/dev/null || true)"

hit="$(python3 - "$payload" <<'PY' 2>/dev/null || true
import json, re, sys
try:
    cmd = (json.loads(sys.argv[1]).get("tool_input") or {}).get("command", "") or ""
except Exception:
    sys.exit(0)

# Drop heredoc bodies: from a `<<'TAG'` / `<<TAG` line to its terminator is DATA, not command.
lines, out, tag = cmd.splitlines(), [], None
for ln in lines:
    if tag is not None:
        if ln.strip() == tag:
            tag = None
        continue
    out.append(ln)
    m = re.search(r"<<-?\s*[\"']?([A-Za-z_][A-Za-z0-9_]*)[\"']?\s*$", ln)
    if m:
        tag = m.group(1)
cmd = "\n".join(out)

# command-position: start of line, or right after a shell separator ; & | ( && ||
LEAD = r"(?:^|[\n;&|(]|&&|\|\|)\s*(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*"
G = LEAD + r"git\s+(?:-\S+\s+)*"     # git, allowing leading env + git's own -C/-c flags

hits = []

# git stash — WHOLE TREE unless a pathspec limits it (`stash push -- <path>` / `stash push <path>`).
# Bare `git stash`, `git stash save ...`, `git stash push` (no path) all stash every tracked change.
for m in re.finditer(G + r"stash\b([^\n;&|]*)", cmd):
    rest = m.group(1)
    verb = (rest.strip().split() or [""])[0]
    # subcommands that operate on a NAMED stash entry, not the whole working tree
    if verb in ("list", "show", "pop", "apply", "drop", "branch", "clear", "create", "store"):
        continue
    # ONLY `git stash push -- <path>` is file-scoped. `save <msg>` is whole-tree (its arg is a MESSAGE, not a
    # pathspec); bare `stash` and `push` without an explicit `-- <path>` stash every tracked change.
    if verb == "push" and " -- " in (" " + rest.strip() + " "):
        continue
    hits.append("git stash (no pathspec — stashes EVERY agent's tracked changes)")
    break

# git checkout . / -- . / -f / --force  (discards whole-tree working changes). Allow `checkout <x> -- <file>`
for m in re.finditer(G + r"checkout\b([^\n;&|]*)", cmd):
    rest = m.group(1)
    if re.search(r"(^|\s)(-f|--force)(\s|$)", rest) or re.search(r"(^|\s)(--\s+)?\.\s*$", rest) \
       or re.search(r"(^|\s)--\s+\.(\s|$)", rest) or re.search(r"(^|\s):/\s*$", rest):
        # but a trailing `-- <realfile>` is fine — only bare `.` / `:/` / `-f` is the clobber
        hits.append("git checkout . / -- . / -f (discards EVERY unstaged change; use `git checkout HEAD -- <file>`)")
        break

# git restore . / -- . / :/  (discards whole-tree). Allow `git restore <file>`.
for m in re.finditer(G + r"restore\b([^\n;&|]*)", cmd):
    rest = m.group(1)
    if re.search(r"(^|\s)(--\s+)?\.\s*$", rest) or re.search(r"(^|\s):/\s*$", rest) \
       or re.search(r"(^|\s)--\s+\.(\s|$)", rest):
        hits.append("git restore . / :/ (discards EVERY unstaged change; use `git restore <file>`)")
        break

# git reset --hard  (discards working + index whole-tree)
if re.search(G + r"reset\s+(?:-\S+\s+)*--hard\b", cmd):
    hits.append("git reset --hard (discards EVERY uncommitted change in the shared tree)")

# git clean -f... with -d/-x (removes untracked — other agents' un-added new files)
if re.search(G + r"clean\s+(?:-\S*\s*)*-\S*f", cmd) and re.search(G + r"clean\s+(?:-\S*\s*)*-\S*[dx]", cmd):
    hits.append("git clean -fd/-fx (deletes EVERY agent's untracked files)")

print(" / ".join(hits))
PY
)"

[ -n "$hit" ] || exit 0

cat >&2 <<EOF
⛔ [clobber-family-guard] refused a WHOLE-TREE-destructive git op on the SHARED main tree:
    $hit

The fleet shares ONE working tree. This op does not touch only your file — it discards or hides
EVERY agent's uncommitted changes at once, and git warns about none of them. (This session a stray
\`git stash\` swept 39 files of other agents' WIP; mem40613.)

Do the same intent, file-scoped:
  • revert one file      → git checkout HEAD -- <file>
  • stash one file       → git stash push -- <file>
  • drop one file's edit → git restore <file>
  • isolate your work    → bh-git.sh agent-start <you>   (your own worktree; agent-push to integrate)

If you REALLY mean the whole tree and you own every change in it, set BH_ALLOW_TREE_CLOBBER=1 on purpose.
EOF
exit 2
