#!/usr/bin/env python3
"""bh-safe-unlink-core.py — batch trash/recover/purge implementation.

Backs `bh safe-unlink` / `bh rm` / `bh trash` (Arthur 2026-08-05 19:22 direct order,
relayed by Shrike/doctor: "把東西都移到trash 然後再用rm... 把垃圾都集中移到一個地方...
做一個bh 的 rm nerve"). This SUPERSEDES the earlier per-target-batch design
(Finch.BH.GenericSafeUnlinkNerveGap, Arthur 2026-07-02 mem32447) with:

  * batch semantics — one `bh rm <path>...` call = one batch dir, manifest.json
    covering every item, relative-path structure preserved under payload/.
  * --dry-run with genuinely zero side effects (no mkdir, no write, no move).
  * five fail-closed rejection rules (git metadata, outside WORK_ROOT, foreign
    agent worktree, dirty git WIP, live comms/decision surfaces) — see
    validate_target() below. Each has an explicit override flag; every
    override is recorded in the manifest.
  * --recover (whole batch or single --path item), fail-closed on collision.
  * --purge <batch-id> / --purge-older-than <N>d, both require --yes and both
    print the item count + total size before doing anything irreversible.
  * cross-device fail-closed (Work lives on ext4 node-x; trash is created
    under the same WORK_ROOT tree specifically so os.replace() stays an
    atomic same-filesystem rename — see _same_device()).

Deliberately does NOT shell out to `gio trash` / `trash-put`: both write into
`~/.local/share/Trash`, a per-user path outside WORK_ROOT that is unreliable
over the shared NFS-adjacent layout this repo runs on and does not give the
"vào một chỗ tập trung" (Arthur: "集中到一個地方") batch/manifest guarantees
this nerve needs — see the evidence doc for the full write-up.

The `.sh` shim (bh-safe-unlink.sh) execs this file so the registry `script:`
path, several external references (body-code-map.yaml, code-corpus-review.json,
the old safe-unlink-selective-purge-ncs.py) and the bare-nerve pattern registry
entry (`command_routes: [rm, unlink, shred]`) all keep working unmodified.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

SHA256_MAX_BYTES = 50 * 1024 * 1024
LIVE_ROOTS = (".bh/inbox", ".bh/sentinel-state", "note/ICD", "note/GPD")
EXTERNAL_DISPOSITION_NEXT_ROUTE = "next-route"
EXTERNAL_NEXT_ROUTE = "parent-audited-external-path"
EXTERNAL_DISPOSITION_EXIT = 6

HELP_TEXT = """\
usage:
  bh safe-unlink [--dry-run] [--reason TEXT] [--force-dirty] [--allow-live]
                 [--external-disposition next-route] [--] <path>...
  bh safe-unlink --list
  bh safe-unlink --recover <batch-id> [--path <original-absolute-path>]
  bh safe-unlink --restore <batch-id>            (alias of --recover, whole batch)
  bh safe-unlink --purge <batch-id> --yes
  bh safe-unlink --purge-older-than <N>d --yes
  bh safe-unlink --status

Also registered as `bh rm` / `bh trash` (same script, deliberate PATH-shadow —
see bh-router.sh _allow_registry_shadow). Moves target(s) into a single batch
dir under $WORK_ROOT/.bh/trash/<UTC-ts>-<slug>-<rand>/ instead of destroying
them; --dry-run is always safe to try first.

Exit statuses:
  3  fail-closed policy refusal (including the default outside-WORK_ROOT refusal)
  5  fail-closed cross-device refusal
  6  explicit external-path classification; no external path was changed and
     a durable receipt was appended to $WORK_ROOT/.bh/trash/ledger.jsonl
"""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ts() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def work_root() -> Path:
    env = os.environ.get("WORK_ROOT")
    inherited = Path(env).resolve() if env else None
    # bh may bind WORK_ROOT to the main tree while running from one of its
    # linked checkouts. That checkout owns its local trash and custody scope.
    # An unrelated explicit fixture root remains authoritative.
    try:
        probe = subprocess.run(
            ["git", "-C", os.getcwd(), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except OSError:
        probe = None
    if probe is not None and probe.returncode == 0 and probe.stdout.strip():
        candidate = Path(probe.stdout.strip()).resolve()
        parts = candidate.parts
        if (inherited is None or candidate.is_relative_to(inherited)) and any(
            part == "worktrees" and index > 0 and parts[index - 1] == ".bh"
            for index, part in enumerate(parts)
        ):
            return candidate

    return inherited or Path(__file__).resolve().parents[2]


def trash_root(root: Path) -> Path:
    return root / ".bh" / "trash"


def ledger_path(root: Path) -> Path:
    return trash_root(root) / "ledger.jsonl"


def _append_ledger(root: Path, entry: dict) -> None:
    lp = ledger_path(root)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with lp.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    dir_fd = os.open(str(lp.parent), os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _slug(text: str, max_len: int = 24) -> str:
    out: list[str] = []
    for ch in text.lower():
        if ch.isalnum():
            out.append(ch)
        elif out and out[-1] != "-":
            out.append("-")
    s = "".join(out).strip("-")
    return s[:max_len].rstrip("-") or "batch"


def make_batch_id(reason: str, first_target: str) -> str:
    base = reason.strip() if reason.strip() else Path(first_target).name
    return f"{_ts()}-{_slug(base)}-{uuid.uuid4().hex[:6]}"


# ---- rejection rules ---------------------------------------------------

def _is_git_metadata(parts: tuple[str, ...]) -> bool:
    # Rule (a): .git, .git/*, and worktree gitdir pointer files/dirs are all
    # reachable through a literal ".git" path component — a worktree's own
    # `.git` is a FILE (not a dir) at its root, and the main repo's per-
    # worktree metadata lives under <repo>/.git/worktrees/<name>/, itself
    # nested under a ".git" component. One component check covers all of it.
    return ".git" in parts


def _resolve_abs(target: str) -> Path:
    p = Path(target)
    if not p.is_absolute():
        p = Path.cwd() / p
    if p.is_symlink():
        # Finch.BH.ICDDeletionIncidentGuardRepair.20260717 (Corvus mem42262):
        # readlink -f resolves ALL symlinks including the target itself. If
        # target IS a symlink, record/operate on its own location, not the
        # resolved destination it points at.
        parent = p.parent.resolve(strict=False)
        return parent / p.name
    return p.resolve(strict=False)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _worktree_owner_segment(path: Path) -> str | None:
    parts = path.parts
    for i, part in enumerate(parts):
        if part == "worktrees" and i > 0 and parts[i - 1] == ".bh":
            if i + 1 < len(parts):
                return parts[i + 1]
    return None


def _is_foreign_worktree(path: Path, root: Path) -> bool:
    # Rule (c): a path under .bh/worktrees/<name>/ belongs to "me" only if
    # <name> is the SAME worktree WORK_ROOT itself resolves inside (i.e. I am
    # currently running from that worktree). Any other <name> — or any
    # .bh/worktrees/* path at all when WORK_ROOT is the main tree — is
    # foreign. This avoids guessing a seat<->dirname mapping (many worktrees
    # are topic-named, not seat-named) and fails closed by construction.
    owner = _worktree_owner_segment(path)
    if owner is None:
        return False
    mine = _worktree_owner_segment(root)
    return owner != mine


def _is_live_surface(rel: Path) -> bool:
    rel_s = rel.as_posix()
    for live in LIVE_ROOTS:
        if rel_s == live or rel_s.startswith(live + "/"):
            return True
    return False


def _git_toplevel(path: Path) -> Path | None:
    probe = path if path.is_dir() else path.parent
    try:
        out = subprocess.run(
            ["git", "-C", str(probe), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except OSError:
        return None
    if out.returncode != 0 or not out.stdout.strip():
        return None
    return Path(out.stdout.strip())


def _git_status(abs_path: Path) -> tuple[bool, bool]:
    """Return (tracked, dirty). Untracked files are never "dirty" — that is
    the ordinary case this tool exists for (scratch/build junk)."""
    top = _git_toplevel(abs_path)
    if top is None:
        return False, False
    try:
        rel = abs_path.relative_to(top)
    except ValueError:
        return False, False
    rel_s = rel.as_posix()
    tracked = subprocess.run(
        ["git", "-C", str(top), "ls-files", "--error-unmatch", "--", rel_s],
        capture_output=True, text=True, timeout=10, check=False,
    ).returncode == 0
    if not tracked:
        return False, False
    status = subprocess.run(
        ["git", "-C", str(top), "status", "--porcelain=v1", "--", rel_s],
        capture_output=True, text=True, timeout=10, check=False,
    )
    dirty = bool(status.stdout.strip())
    return True, dirty


def _same_device(a: Path, b: Path) -> bool:
    # Explicit, documented test hook (spec: "跨裝置 fail-closed（可 mock）") —
    # no real second filesystem is required to exercise the refusal path.
    if os.environ.get("BH_TRASH_SIMULATE_CROSS_DEVICE"):
        return False
    try:
        return os.stat(a).st_dev == os.stat(b).st_dev
    except OSError:
        return True  # can't tell -> do not manufacture a false refusal


def _resolve_batch_dir(root: Path, batch_id: str) -> Path | None:
    """Confine --recover/--purge batch-id arguments to a direct child of the
    trash root. A batch_id containing "/" or ".." (e.g. "../ledger.jsonl" or
    "../../etc") must never let --purge/--recover escape $WORK_ROOT/.bh/trash/
    — returns None (caller treats as not-found) instead of resolving through."""
    if not batch_id or "/" in batch_id or "\\" in batch_id or batch_id in (".", ".."):
        return None
    tr = trash_root(root).resolve(strict=False)
    candidate = (tr / batch_id).resolve(strict=False)
    if candidate.parent != tr:
        return None
    return tr / batch_id


class Violation(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_target(raw: str, root: Path, force_dirty: bool, allow_live: bool) -> dict:
    abs_path = _resolve_abs(raw)
    if not abs_path.exists() and not abs_path.is_symlink():
        raise Violation("not-found", f"not found: {raw}")

    if not _inside(abs_path, root):
        raise Violation("outside-work-root", f"outside WORK_ROOT: {raw} -> {abs_path}")

    if _is_git_metadata(abs_path.parts):
        raise Violation("git-metadata", f".git / worktree metadata is never trashable: {raw}")

    if _is_foreign_worktree(abs_path, root):
        owner = _worktree_owner_segment(abs_path)
        raise Violation("foreign-worktree", f"belongs to another agent's worktree ({owner}): {raw}")

    rel = abs_path.relative_to(root)
    if _is_live_surface(rel) and not allow_live:
        raise Violation("live-surface", f"live comms/decision surface, needs --allow-live: {raw}")

    tracked, dirty = _git_status(abs_path)
    if dirty and not force_dirty:
        raise Violation("dirty-wip", f"git-tracked with uncommitted changes, needs --force-dirty: {raw}")

    st = abs_path.lstat()
    is_dir = abs_path.is_dir() and not abs_path.is_symlink()
    size = 0
    if is_dir:
        for dirpath, _dirnames, filenames in os.walk(abs_path):
            for fn in filenames:
                fp = Path(dirpath) / fn
                try:
                    size += fp.lstat().st_size
                except OSError:
                    pass
    else:
        size = st.st_size

    sha256 = None
    sha_skip = None
    if is_dir:
        sha_skip = "directory"
    elif size > SHA256_MAX_BYTES:
        sha_skip = f"size>{SHA256_MAX_BYTES}-bytes"
    else:
        h = hashlib.sha256()
        try:
            with abs_path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    h.update(chunk)
            sha256 = h.hexdigest()
        except OSError as exc:
            sha_skip = f"unreadable:{exc}"

    return {
        "raw": raw,
        "original_path": str(abs_path),
        "relative_path": rel.as_posix(),
        "basename": abs_path.name,
        "is_dir": is_dir,
        "size_bytes": size,
        "mtime": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "git_tracked": tracked,
        "git_dirty": dirty,
        "sha256": sha256,
        "sha256_skipped_reason": sha_skip,
    }


# ---- commands -----------------------------------------------------------

def cmd_external_disposition(args, root: Path, violations: list[tuple[str, str, str]]) -> int:
    external_paths = [
        {"raw": raw, "resolved_path": str(_resolve_abs(raw))}
        for raw, _code, _message in violations
    ]
    caller = os.environ.get("BH_AGENT") or os.environ.get("BH_SEAT") or os.environ.get("USER") or "unknown"
    _append_ledger(root, {
        "caller_seat": caller,
        "classification": "outside-work-root",
        "disposition": EXTERNAL_DISPOSITION_NEXT_ROUTE,
        "exit_code": EXTERNAL_DISPOSITION_EXIT,
        "external_paths": external_paths,
        "next_route": EXTERNAL_NEXT_ROUTE,
        "op": "external-disposition",
        "reason_code": "outside-work-root",
        "ts": _now_iso(),
        "work_root": str(root),
    })
    print(
        f"safe-unlink: classified [outside-work-root] — no path moved; "
        f"next_route={EXTERNAL_NEXT_ROUTE}; receipt={ledger_path(root)}",
        file=sys.stderr,
    )
    return EXTERNAL_DISPOSITION_EXIT

def cmd_unlink(args, root: Path) -> int:
    items: list[dict] = []
    violations: list[tuple[str, str, str]] = []
    for raw in args.paths:
        try:
            items.append(validate_target(raw, root, args.force_dirty, args.allow_live))
        except Violation as v:
            violations.append((raw, v.code, v.message))

    if (
        violations
        and not args.dry_run
        and getattr(args, "external_disposition", None) == EXTERNAL_DISPOSITION_NEXT_ROUTE
        and all(code == "outside-work-root" for _raw, code, _message in violations)
    ):
        return cmd_external_disposition(args, root, violations)

    if violations:
        for raw, code, msg in violations:
            print(f"REFUSE [{code}] {msg}", file=sys.stderr)
        print(f"safe-unlink: batch refused — {len(violations)} violation(s), 0 moved", file=sys.stderr)
        return 3

    if not items:
        print(HELP_TEXT, file=sys.stderr)
        return 2

    batch_id = make_batch_id(args.reason or "", items[0]["raw"])
    tr = trash_root(root)
    batch_dir = tr / batch_id
    payload_dir = batch_dir / "payload"

    if args.dry_run:
        total = sum(i["size_bytes"] for i in items)
        print(f"DRY-RUN: would create batch {batch_id} ({len(items)} item(s), {total} bytes) — zero side effects")
        for i in items:
            tag = "DIR " if i["is_dir"] else "FILE"
            print(f"  ACCEPT [{tag}] {i['original_path']} ({i['size_bytes']}B tracked={i['git_tracked']} dirty={i['git_dirty']})")
        return 0

    device_probe = tr if tr.exists() else (root / ".bh")
    if not _same_device(root, device_probe):
        print(
            "safe-unlink: FAIL-CLOSED — trash root would be on a different device than the "
            "target(s); a rename would not be atomic across that boundary. Refusing (no partial "
            "state, nothing moved).",
            file=sys.stderr,
        )
        return 5

    payload_dir.mkdir(parents=True, exist_ok=True)
    caller = os.environ.get("BH_AGENT") or os.environ.get("BH_SEAT") or os.environ.get("USER") or "unknown"
    manifest = {
        "batch_id": batch_id,
        "created_at": _now_iso(),
        "caller_seat": caller,
        "cwd": os.getcwd(),
        "reason": args.reason or "",
        "work_root": str(root),
        "flags": {"force_dirty": bool(args.force_dirty), "allow_live": bool(args.allow_live)},
        "items": [],
    }

    moved: list[tuple[Path, Path]] = []
    try:
        for i in items:
            src = Path(i["original_path"])
            dst = payload_dir / i["relative_path"]
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.replace(src, dst)  # same-filesystem atomic rename (device checked above)
            entry = dict(i)
            entry["trash_relative_path"] = i["relative_path"]
            entry["moved_at"] = _now_iso()
            manifest["items"].append(entry)
            moved.append((src, dst))
    except OSError as exc:
        for src, dst in reversed(moved):
            try:
                os.replace(dst, src)
            except OSError:
                pass
        print(f"safe-unlink: FAILED mid-batch move ({exc}) — rolled back {len(moved)} already-moved item(s)", file=sys.stderr)
        return 4

    (batch_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    _append_ledger(root, {"op": "unlink", "batch_id": batch_id, "count": len(items),
                           "size_bytes": sum(i["size_bytes"] for i in items), "caller_seat": caller, "ts": _now_iso()})

    total = sum(i["size_bytes"] for i in items)
    print(f"safe-unlink: batch {batch_id} — moved {len(items)} item(s), {total}B → {batch_dir} "
          f"(recover: bh safe-unlink --recover {batch_id})")
    return 0


def cmd_list(root: Path) -> int:
    tr = trash_root(root)
    if not tr.is_dir():
        print("(trash empty)")
        return 0
    batches = sorted(p for p in tr.iterdir() if p.is_dir())
    if not batches:
        print("(trash empty)")
        return 0
    for b in batches:
        mf = b / "manifest.json"
        if not mf.is_file():
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        payload_dir = b / "payload"
        items = data.get("items", [])
        remaining = 0
        size_remaining = 0
        for item in items:
            p = payload_dir / item["trash_relative_path"]
            if p.exists() or p.is_symlink():
                remaining += 1
                size_remaining += item.get("size_bytes", 0)
        print(f"{data.get('batch_id', b.name)}  {data.get('created_at', '?')}  "
              f"items={remaining}/{len(items)}  size={size_remaining}B  reason={data.get('reason') or '-'}")
    return 0


def cmd_recover(args, root: Path) -> int:
    batch_dir = _resolve_batch_dir(root, args.batch_id)
    if batch_dir is None:
        print(f"safe-unlink: no such batch id: {args.batch_id}", file=sys.stderr)
        return 1
    mf = batch_dir / "manifest.json"
    if not batch_dir.is_dir() or not mf.is_file():
        print(f"safe-unlink: no such batch id: {args.batch_id}", file=sys.stderr)
        return 1
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"safe-unlink: manifest corrupt for {args.batch_id}: {exc}", file=sys.stderr)
        return 1

    payload_dir = batch_dir / "payload"
    items = data.get("items", [])
    if args.path:
        items = [it for it in items if it.get("original_path") == args.path]
        if not items:
            print(f"safe-unlink: no item with original_path={args.path} in batch {args.batch_id}", file=sys.stderr)
            return 1

    conflicts: list[str] = []
    plan: list[tuple[Path, Path]] = []
    for it in items:
        src = payload_dir / it["trash_relative_path"]
        dst = Path(it["original_path"])
        if not src.exists() and not src.is_symlink():
            continue  # already recovered earlier
        if dst.exists() or dst.is_symlink():
            conflicts.append(str(dst))
            continue
        plan.append((src, dst))

    if conflicts:
        for c in conflicts:
            print(f"safe-unlink: RECOVER REFUSED — target already exists (not overwriting): {c}", file=sys.stderr)
        return 1

    if not plan:
        print(f"safe-unlink: nothing to recover for batch {args.batch_id}" + (f" path={args.path}" if args.path else ""))
        return 0

    for src, dst in plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        os.replace(src, dst)
        print(f"safe-unlink: restored {dst}")

    _append_ledger(root, {"op": "recover", "batch_id": args.batch_id, "path": args.path,
                           "restored": [str(d) for _, d in plan], "ts": _now_iso()})

    remaining_any = any(
        (payload_dir / it["trash_relative_path"]).exists() or (payload_dir / it["trash_relative_path"]).is_symlink()
        for it in data.get("items", [])
    )
    if not remaining_any:
        shutil.rmtree(batch_dir, ignore_errors=True)
    return 0


def _scan_payload(batch_dir: Path) -> tuple[dict[str, int], set[str]] | None:
    """Return live payload leaves and directories without following links."""
    try:
        batch_stat = batch_dir.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(batch_stat.st_mode):
        return None

    payload_dir = batch_dir / "payload"
    try:
        payload_stat = payload_dir.lstat()
    except FileNotFoundError:
        return {}, {""}
    except OSError:
        return None
    if not stat.S_ISDIR(payload_stat.st_mode):
        return None

    leaves: dict[str, int] = {}
    directories = {""}
    pending = [payload_dir]
    while pending:
        current = pending.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    path = Path(entry.path)
                    try:
                        entry_stat = path.lstat()
                    except OSError:
                        return None
                    relative = path.relative_to(payload_dir).as_posix()
                    if stat.S_ISDIR(entry_stat.st_mode):
                        directories.add(relative)
                        pending.append(path)
                    else:
                        leaves[relative] = entry_stat.st_size
        except OSError:
            return None
    return leaves, directories


def _manifest_relative_path(value: object) -> str | None:
    if not isinstance(value, str) or not value or "\\" in value:
        return None
    path = PurePosixPath(value)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        return None
    if path.parts == (".",):
        return ""
    if not path.parts or any(part == "" for part in path.parts):
        return None
    return "/".join(path.parts)


def _manifest_summary(data: object, leaves: dict[str, int], directories: set[str]) -> tuple[int, int] | None:
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        return None

    covered: set[str] = set()
    seen: set[str] = set()
    declared_total = 0
    items = data["items"]
    for item in items:
        if not isinstance(item, dict):
            return None
        relative = _manifest_relative_path(item.get("trash_relative_path"))
        declared_size = item.get("size_bytes")
        if relative is None or type(declared_size) is not int or declared_size < 0:
            return None
        if relative in seen:
            return None
        seen.add(relative)

        if relative in leaves:
            live_paths = {relative}
            observed_size = leaves[relative]
        elif relative in directories:
            prefix = f"{relative}/" if relative else ""
            live_paths = {path for path in leaves if path.startswith(prefix)}
            observed_size = sum(leaves[path] for path in live_paths)
        else:
            return None

        if observed_size != declared_size or covered.intersection(live_paths):
            return None
        covered.update(live_paths)
        declared_total += declared_size

    if covered != set(leaves):
        return None
    return len(items), declared_total


def _batch_summary(batch_dir: Path) -> tuple[int, int] | None:
    observed = _scan_payload(batch_dir)
    if observed is None:
        return None
    leaves, directories = observed
    observed_summary = (len(leaves), sum(leaves.values()))

    mf = batch_dir / "manifest.json"
    try:
        manifest_stat = mf.lstat()
    except FileNotFoundError:
        return observed_summary
    except OSError:
        return observed_summary
    if not stat.S_ISREG(manifest_stat.st_mode):
        return observed_summary
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return observed_summary

    return _manifest_summary(data, leaves, directories) or observed_summary


def cmd_purge(args, root: Path) -> int:
    batch_dir = _resolve_batch_dir(root, args.batch_id)
    if batch_dir is None or not batch_dir.is_dir():
        print(f"safe-unlink: no such batch id: {args.batch_id}", file=sys.stderr)
        return 1
    summary = _batch_summary(batch_dir)
    if summary is None:
        print(f"safe-unlink: refusing — cannot account payload for batch {args.batch_id}", file=sys.stderr)
        return 1
    count, size = summary
    print(f"safe-unlink: purge target batch={args.batch_id} items={count} size={size}B")
    if not args.yes:
        print("safe-unlink: refusing — pass --yes to confirm permanent deletion", file=sys.stderr)
        return 3
    shutil.rmtree(batch_dir)
    _append_ledger(root, {"op": "purge", "batch_id": args.batch_id, "item_count": count, "size_bytes": size, "ts": _now_iso()})
    print(f"safe-unlink: purged batch {args.batch_id} ({count} item(s), {size}B)")
    return 0


def cmd_purge_older_than(args, root: Path) -> int:
    tr = trash_root(root)
    if not tr.is_dir():
        print("(trash empty)")
        return 0
    m = re.fullmatch(r"(\d+)d", args.older_than)
    if not m:
        print(f"safe-unlink: bad --purge-older-than value (want e.g. 30d): {args.older_than}", file=sys.stderr)
        return 2
    days = int(m.group(1))
    cutoff = time.time() - days * 86400
    targets = []
    for b in sorted(tr.iterdir()):
        if not b.is_dir():
            continue
        try:
            mtime = b.stat().st_mtime
        except OSError:
            continue
        if mtime <= cutoff:
            targets.append(b)

    total_count = 0
    total_size = 0
    summaries = []
    for b in targets:
        summary = _batch_summary(b)
        if summary is None:
            print(f"safe-unlink: refusing — cannot account payload for batch {b.name}", file=sys.stderr)
            return 1
        c, s = summary
        summaries.append((b, c, s))
        total_count += c
        total_size += s

    print(f"safe-unlink: purge-older-than {args.older_than} — {len(targets)} batch(es), {total_count} item(s), {total_size}B")
    for b, c, s in summaries:
        print(f"  {b.name}  items={c}  size={s}B")
    if not args.yes:
        print("safe-unlink: refusing — pass --yes to confirm permanent deletion", file=sys.stderr)
        return 3
    for b, c, s in summaries:
        shutil.rmtree(b, ignore_errors=True)
        _append_ledger(root, {"op": "purge-older-than", "batch_id": b.name, "item_count": c,
                               "size_bytes": s, "older_than": args.older_than, "ts": _now_iso()})
    print(f"safe-unlink: purged {len(targets)} batch(es), {total_count} item(s), {total_size}B")
    return 0


def cmd_status(root: Path) -> int:
    tr = trash_root(root)
    tr.mkdir(parents=True, exist_ok=True)
    batches = [p for p in tr.iterdir() if p.is_dir()]
    total_size = 0
    for b in batches:
        s = _batch_summary(b)
        if s:
            total_size += s[1]
    print(f"safe-unlink trash: root={tr} batches={len(batches)} size={total_size}B")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    root = work_root()

    if not argv or argv[0] in ("-h", "--help"):
        print(HELP_TEXT)
        return 0

    if argv[0] == "--list":
        return cmd_list(root)
    if argv[0] == "--status":
        return cmd_status(root)
    if argv[0] in ("--recover", "--restore"):
        p = argparse.ArgumentParser(prog="bh safe-unlink --recover", add_help=False)
        p.add_argument("batch_id")
        p.add_argument("--path")
        try:
            args = p.parse_args(argv[1:])
        except SystemExit:
            return 2
        return cmd_recover(args, root)
    if argv[0] == "--purge":
        p = argparse.ArgumentParser(prog="bh safe-unlink --purge", add_help=False)
        p.add_argument("batch_id")
        p.add_argument("--yes", action="store_true")
        try:
            args = p.parse_args(argv[1:])
        except SystemExit:
            return 2
        return cmd_purge(args, root)
    if argv[0] == "--purge-older-than":
        p = argparse.ArgumentParser(prog="bh safe-unlink --purge-older-than", add_help=False)
        p.add_argument("older_than")
        p.add_argument("--yes", action="store_true")
        try:
            args = p.parse_args(argv[1:])
        except SystemExit:
            return 2
        return cmd_purge_older_than(args, root)

    p = argparse.ArgumentParser(prog="bh safe-unlink", add_help=False)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--reason", default="")
    p.add_argument("--force-dirty", action="store_true")
    p.add_argument("--allow-live", action="store_true")
    p.add_argument(
        "--external-disposition",
        choices=(EXTERNAL_DISPOSITION_NEXT_ROUTE,),
        metavar="MODE",
        help="classify an outside-WORK_ROOT path with MODE=next-route (exit 6)",
    )
    p.add_argument("paths", nargs="*")
    try:
        args = p.parse_args(argv)
    except SystemExit:
        return 2
    if not args.paths:
        print(HELP_TEXT, file=sys.stderr)
        return 2
    return cmd_unlink(args, root)


if __name__ == "__main__":
    raise SystemExit(main())
