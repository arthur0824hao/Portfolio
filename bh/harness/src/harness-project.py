#!/usr/bin/env python3
"""harness-project.py -- bh harness-project: render .bh/config/harness-book.yaml into per-platform
staging fragments for Claude Code (cc), Codex (codex), and OpenCode (opencode).

Arthur 2026-08-03 19:24 directive: a harness declared once in the SSoT must be projectable to every
runtime actually in use (cc, codex, opencode) -- not left as a cc-only change. This tool is the
generator half of that contract; .bh/config/harness-book.yaml is the SSoT half.

DRY-RUN / STAGING ONLY. This tool NEVER writes to a live runtime config. It refuses (fail-closed,
exit 2) if --stage-dir resolves under any of:
  ~/.claude, ~/.codex, ~/.config/opencode, <WORK_ROOT>/.opencode, <WORK_ROOT>/.claude, <WORK_ROOT>/.codex
Live wiring (copying staged fragments into those real locations) is a separate, explicitly-authorized
step a main-tree session takes after reviewing the staged output -- see
.bh/evidence/woodpecker/harness-engine-inventory-20260803.md section 4.

Validation is fail-closed on the WHOLE render: if any harness entry in the book is missing a
required field, or any platform entry is missing `status` / has an unrecognized `status` / is
missing the conditionally-required script-or-plugin field, NO fragment is written for ANY harness --
a partially-rendered harness surface is a worse failure mode than a loud refusal (see harness-book.yaml
policy.fail_mode: closed).

Output layout under --stage-dir (default: .bh/staging/harness-project/):
  cc/hooks-fragment.json          -- {"hooks": {<event>: [...]}} subset, cc-shaped
  cc/statusline-fragment.json     -- {"statusLine": {...}} subset, cc-shaped (only if any statusline
                                      harness has a cc script)
  codex/hooks-fragment.json       -- {"hooks": {<event>: [...]}} subset, codex-shaped
  codex/native-notes.md           -- human-readable notes for native-equivalent/gap entries that don't
                                      map onto codex's discrete hooks.json schema (e.g. statusline)
  opencode/plugins/<id>.js        -- one real, working plugin scaffold per harness with an opencode
                                      `plugin` or `script` entry (the piece the pre-existing
                                      hook-adapter.py render_oc/write_oc left as an unimplemented stub)
  opencode/opencode-plugin-array.json -- {"plugin": ["./plugins/<id>.js", ...]} fragment, ready to be
                                      merged into the real Work/.opencode/opencode.json "plugin" array
  MANIFEST.json                   -- content-hash-keyed summary of every file written, for the PAT's
                                      idempotency check and for a human reviewer's overview

Idempotency: no wall-clock timestamp is embedded in any rendered file's content (a
`generated_from_hash` field carries the SHA-256 of the parsed SSoT content instead) so re-running
against an unchanged harness-book.yaml produces byte-identical output on every file.

Usage:
  bh harness-project [--book PATH] [--stage-dir PATH] [--check-only]
Exit codes:
  0  rendered (or --check-only validated) successfully
  2  fail-closed: SSoT missing/unreadable/malformed, or --stage-dir resolves under a live config root
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover - environment precondition, not exercised in PAT
    print("ERROR: PyYAML required", file=sys.stderr)
    sys.exit(2)

# WORK_ROOT resolution: prefer an explicit env override (matches the WORK_ROOT-env + agent-slots.yaml
# SSoT convention used elsewhere in BH), else derive from this file's own location so the tool naturally
# targets whichever tree (main checkout or an agent worktree) it is actually running from --
# harness-book.yaml lives in the same tree as this script, so path-derivation keeps them paired.
_ENV_WORK_ROOT = os.environ.get("WORK_ROOT")
WORK_ROOT = Path(_ENV_WORK_ROOT) if _ENV_WORK_ROOT else Path(__file__).resolve().parents[3]
DEFAULT_BOOK = WORK_ROOT / ".bh/config/harness-book.yaml"
DEFAULT_STAGE_DIR = WORK_ROOT / ".bh/staging/harness-project"

# Defense-in-depth: --stage-dir must never resolve under any of these live-config roots, even if the
# SSoT default above is overridden. Checked by prefix after resolving symlinks (best-effort — a
# not-yet-existing path can't be resolved through a symlink that doesn't exist yet, so we also check
# the string form of the unresolved path).
_FORBIDDEN_ROOTS = [
    Path.home() / ".claude",
    Path.home() / ".codex",
    Path.home() / ".config" / "opencode",
    WORK_ROOT / ".opencode",
    WORK_ROOT / ".claude",
    WORK_ROOT / ".codex",
]


class HarnessBookError(Exception):
    """Raised on any SSoT validation failure. Caught at top level -> exit 2, nothing written."""


def _is_forbidden(stage_dir: Path) -> bool:
    candidates = {stage_dir}
    try:
        candidates.add(stage_dir.resolve())
    except Exception:
        pass
    for forbidden in _FORBIDDEN_ROOTS:
        forbidden_resolved = forbidden
        try:
            forbidden_resolved = forbidden.resolve()
        except Exception:
            pass
        for cand in candidates:
            for f in (forbidden, forbidden_resolved):
                try:
                    if cand == f or f in cand.parents or cand in f.parents:
                        return True
                except Exception:
                    continue
    return False


def load_book(path: Path) -> dict:
    if not path.exists():
        raise HarnessBookError(f"harness-book not found: {path}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HarnessBookError(f"cannot read harness-book: {exc}") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise HarnessBookError(f"harness-book is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise HarnessBookError("harness-book top level must be a mapping")
    data["_raw_text"] = raw
    return data


def validate_book(book: dict) -> None:
    """Fail-closed structural validation. Raises HarnessBookError on the first problem found, with
    enough detail to fix it. Never returns a partial-ok verdict."""
    required_fields = book.get("required_fields")
    platform_ids = book.get("platform_ids")
    status_values = book.get("status_values")
    required_platform_fields = book.get("required_platform_fields")
    cond = book.get("conditionally_required_platform_fields") or {}
    cond_statuses = set(cond.get("statuses") or [])
    cond_any_of = cond.get("any_of") or []

    for key, label in (
        (required_fields, "required_fields"),
        (platform_ids, "platform_ids"),
        (status_values, "status_values"),
        (required_platform_fields, "required_platform_fields"),
    ):
        if not key or not isinstance(key, list):
            raise HarnessBookError(f"harness-book missing or malformed top-level `{label}` list")

    harnesses = book.get("harnesses")
    if not isinstance(harnesses, list) or not harnesses:
        raise HarnessBookError("harness-book has no `harnesses` list (or it is empty)")

    seen_ids: set[str] = set()
    for idx, entry in enumerate(harnesses):
        loc = f"harnesses[{idx}]"
        if not isinstance(entry, dict):
            raise HarnessBookError(f"{loc} is not a mapping")
        missing = [f for f in required_fields if f not in entry]
        if missing:
            raise HarnessBookError(f"{loc} (id={entry.get('id', '?')}) missing required field(s): {missing}")
        hid = entry["id"]
        if hid in seen_ids:
            raise HarnessBookError(f"duplicate harness id: {hid}")
        seen_ids.add(hid)
        category = entry.get("category")
        category_values = book.get("category_values") or []
        if category_values and category not in category_values:
            raise HarnessBookError(f"harness '{hid}' has unrecognized category: {category!r}")
        platforms = entry.get("platforms")
        if not isinstance(platforms, dict) or not platforms:
            raise HarnessBookError(f"harness '{hid}' has no `platforms` mapping")
        for pid, pentry in platforms.items():
            ploc = f"harness '{hid}' platform '{pid}'"
            if pid not in platform_ids:
                raise HarnessBookError(f"{ploc}: not a recognized platform id (expected one of {platform_ids})")
            if not isinstance(pentry, dict):
                raise HarnessBookError(f"{ploc}: platform entry is not a mapping")
            pmissing = [f for f in required_platform_fields if f not in pentry]
            if pmissing:
                raise HarnessBookError(f"{ploc}: missing required platform field(s): {pmissing}")
            status = pentry.get("status")
            if status not in status_values:
                raise HarnessBookError(f"{ploc}: status {status!r} not in {status_values}")
            if status in cond_statuses and cond_any_of:
                if not any(f in pentry for f in cond_any_of):
                    raise HarnessBookError(
                        f"{ploc}: status={status!r} requires at least one of {cond_any_of} to be present"
                    )


def content_hash(book: dict) -> str:
    return hashlib.sha256(book["_raw_text"].encode("utf-8")).hexdigest()[:16]


def _write(stage_dir: Path, rel: str, content: str, manifest: dict) -> None:
    dest = stage_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(content, encoding="utf-8")
    manifest[rel] = hashlib.sha256(content.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# cc renderer
# ---------------------------------------------------------------------------

def render_cc(harnesses: list[dict], book_hash: str) -> tuple[dict, dict | None]:
    """Returns (hooks_fragment, statusline_fragment_or_None). hooks_fragment is the `hooks:` subset
    of settings.json shaped exactly like the live schema (event -> [{matcher?, hooks:[...]}])."""
    events: dict[str, list] = {}
    statusline_fragment: dict | None = None
    for h in harnesses:
        p = h["platforms"].get("cc")
        if not p or p["status"] != "wired":
            continue
        if h["category"] == "hook_bundle":
            ev = p["event"]
            entry = {"type": "command", "command": p.get("script", "")}
            group = {"hooks": [entry]}
            if p.get("matcher"):
                group["matcher"] = p["matcher"]
            events.setdefault(ev, []).append(group)
        elif h["category"] == "statusline":
            statusline_fragment = {
                "type": "command",
                "command": p.get("script", ""),
                "_generated_from_hash": book_hash,
                "_harness_id": h["id"],
            }
    hooks_fragment = {"hooks": events, "_generated_from_hash": book_hash}
    return hooks_fragment, statusline_fragment


# ---------------------------------------------------------------------------
# codex renderer
# ---------------------------------------------------------------------------

def render_codex(harnesses: list[dict], book_hash: str) -> tuple[dict, list[str]]:
    """Returns (hooks_fragment, native_notes_lines). hooks_fragment covers only harnesses whose codex
    platform entry is `wired` or `gap` with category hook_bundle (codex has a real discrete-event hooks
    schema, same shape as cc's, just without the settings.json wrapper). native-equivalent / statusline-
    category entries never belong in the JSON fragment -- they get a human notes file instead, because
    forcing them into a fake hooks.json entry would misrepresent codex's actual native mechanism."""
    events: dict[str, list] = {}
    notes: list[str] = []
    for h in harnesses:
        p = h["platforms"].get("codex")
        if not p:
            continue
        status = p["status"]
        if h["category"] == "hook_bundle" and status in ("wired", "gap"):
            ev = p["event"]
            entry = {"type": "command", "command": p.get("script", "")}
            if status == "gap":
                entry["_staged_gap"] = True
            group_key_matcher = p.get("matcher")
            group = {"hooks": [entry]}
            if group_key_matcher:
                group["matcher"] = group_key_matcher
            events.setdefault(ev, []).append(group)
            if status == "gap":
                notes.append(
                    f"- `{h['id']}` (gap): staged event `{ev}` matcher `{group_key_matcher or '(none)'}` "
                    f"-> `{p.get('script', '')}`. {p.get('notes', '').strip()}"
                )
        elif h["category"] == "statusline":
            notes.append(
                f"- `{h['id']}` (status={status}): {p.get('notes', '').strip() or 'no notes'} "
                f"(codex event descriptor: `{p.get('event', '?')}`)"
            )
    hooks_fragment = {"hooks": events, "_generated_from_hash": book_hash}
    return hooks_fragment, notes


# ---------------------------------------------------------------------------
# opencode renderer -- the real projector; the piece hook-adapter.py's render_oc/write_oc left as an
# unimplemented stub ({"hooks_planned": [names]}, never a working plugin).
# ---------------------------------------------------------------------------

_OC_PLUGIN_TEMPLATE = '''// {plugin_basename} -- generated by `bh harness-project` from .bh/config/harness-book.yaml
// harness id: {harness_id}  |  generated_from_hash: {book_hash}
//
// STAGED CANDIDATE, not live-wired. Do not copy into Work/.opencode/plugin(s)/ without reviewing this
// file and adding its path to Work/.opencode/opencode.json's "plugin" array (see
// .bh/evidence/woodpecker/harness-engine-inventory-20260803.md section 4).
//
// {description}
//
// Pattern follows the two existing live opencode plugins as precedent:
//   .opencode/plugin/chat-arthur-question-guard.js   (spawnSync a bash script, fail-open, session.idle)
//   .opencode/plugins/bh-nerve-gate.js                (tool.execute.before, delegates to a `bh` nerve)
// This harness is declared for opencode event `{event}`, so the closest matching plugin hook point is
// used below -- adjust to the actual opencode plugin API surface during live-wiring review; this
// scaffold intentionally keeps the fail-open contract (any internal error -> do nothing, never trap
// the harness).

import {{ spawnSync }} from "node:child_process";

const WORK_ROOT = process.env.WORK_ROOT || "{work_root}";
const SCRIPT = {script_json};

function runHarnessScript(extraArgs) {{
  if (!SCRIPT) return "";
  try {{
    const r = spawnSync("bash", [SCRIPT, ...(extraArgs || [])], {{
      encoding: "utf8",
      timeout: 15000,
      env: {{ ...process.env, WORK_ROOT }},
    }});
    return (r.stdout || "").trim();
  }} catch (_) {{
    return ""; // fail-open: never trap the harness on a script error
  }}
}}

export default {{
  name: "{harness_id}",
  // TODO(live-wiring review): confirm this is the correct opencode plugin hook export for event
  // `{event}` against the opencode version actually installed before copying out of staging.
  "{oc_hook_name}": async (input, output) => {{
    try {{
      const brief = runHarnessScript();
      if (brief) {{
        output.context = (output.context || "") + "\\n" + brief;
      }}
    }} catch (_) {{
      // fail-open
    }}
  }},
}};
'''

_OC_HOOK_NAME_BY_EVENT = {
    "tool.execute.after": "tool.execute.after",
    "tool.execute.before": "tool.execute.before",
}


def _oc_hook_name(event: str) -> str:
    for prefix, name in _OC_HOOK_NAME_BY_EVENT.items():
        if event.startswith(prefix):
            return name
    return "session.idle"


def render_opencode(harnesses: list[dict], book_hash: str) -> tuple[dict[str, str], list[str]]:
    """Returns (plugin_files: {relpath: content}, plugin_array_entries). Only harnesses whose opencode
    platform entry declares a `plugin` field get a real generated file -- native-equivalent entries with
    no plugin field are intentionally skipped (nothing to render onto a substrate that has no hook point,
    per harness-book.yaml's conditionally_required_platform_fields contract)."""
    files: dict[str, str] = {}
    plugin_array: list[str] = []
    for h in harnesses:
        p = h["platforms"].get("opencode")
        if not p or not p.get("plugin"):
            continue
        plugin_path = p["plugin"]  # e.g. ".opencode/plugins/interoception-brief.js"
        basename = Path(plugin_path).name
        rel = f"opencode/plugins/{basename}"
        event = p.get("event", "")
        content = _OC_PLUGIN_TEMPLATE.format(
            plugin_basename=basename,
            harness_id=h["id"],
            book_hash=book_hash,
            description=h.get("description", "").strip().replace("\n", "\n// "),
            event=event,
            work_root=str(WORK_ROOT),
            script_json=json.dumps(p.get("script", "")),
            oc_hook_name=_oc_hook_name(event),
        )
        existing = files.get(rel)
        if existing is not None:
            if existing != content:
                raise HarnessBookError(f"OpenCode plugin output path collision: {rel}")
            # Exact duplicate harness entries produce identical bytes and the same plugin-array
            # reference. Keep one generated file/reference; never silently replace distinct behavior.
            continue
        files[rel] = content
        plugin_array.append(f"./plugins/{basename}")
    return files, plugin_array


def project(book: dict, stage_dir: Path) -> dict:
    validate_book(book)
    harnesses = book["harnesses"]
    book_hash = content_hash(book)

    manifest: dict[str, str] = {}

    cc_hooks, cc_statusline = render_cc(harnesses, book_hash)
    _write(stage_dir, "cc/hooks-fragment.json", json.dumps(cc_hooks, indent=2, sort_keys=True) + "\n", manifest)
    if cc_statusline is not None:
        _write(
            stage_dir,
            "cc/statusline-fragment.json",
            json.dumps({"statusLine": cc_statusline}, indent=2, sort_keys=True) + "\n",
            manifest,
        )

    codex_hooks, codex_notes = render_codex(harnesses, book_hash)
    _write(stage_dir, "codex/hooks-fragment.json", json.dumps(codex_hooks, indent=2, sort_keys=True) + "\n", manifest)
    notes_body = (
        "# codex native-notes (generated_from_hash={})\n\n"
        "Entries that do not map onto codex's discrete hooks.json schema (native-equivalent mechanisms,\n"
        "or hook_bundle gaps already covered in hooks-fragment.json get a one-line cross-reference here\n"
        "too), for a human reviewer doing live-wiring.\n\n{}\n"
    ).format(book_hash, "\n".join(codex_notes) if codex_notes else "(none)")
    _write(stage_dir, "codex/native-notes.md", notes_body, manifest)

    oc_files, oc_plugin_array = render_opencode(harnesses, book_hash)
    for rel, content in sorted(oc_files.items()):
        _write(stage_dir, rel, content, manifest)
    oc_array_fragment = {
        "plugin": sorted(oc_plugin_array),
        "_generated_from_hash": book_hash,
        "_note": "merge these paths into the live Work/.opencode/opencode.json \"plugin\" array during "
        "live-wiring review; do not overwrite the existing chat-arthur-question-guard.js entry.",
    }
    _write(
        stage_dir,
        "opencode/opencode-plugin-array.json",
        json.dumps(oc_array_fragment, indent=2, sort_keys=True) + "\n",
        manifest,
    )

    manifest_out = {
        "generated_from_hash": book_hash,
        "harness_count": len(harnesses),
        "files": dict(sorted(manifest.items())),
    }
    _write(stage_dir, "MANIFEST.json", json.dumps(manifest_out, indent=2, sort_keys=True) + "\n", {})

    return manifest_out


def main() -> int:
    ap = argparse.ArgumentParser(description="Render harness-book.yaml into per-platform staging fragments.")
    ap.add_argument("--book", type=Path, default=DEFAULT_BOOK)
    ap.add_argument("--stage-dir", type=Path, default=DEFAULT_STAGE_DIR)
    ap.add_argument("--check-only", action="store_true", help="validate the book only; write nothing")
    args = ap.parse_args()

    if not args.check_only and _is_forbidden(args.stage_dir):
        print(
            f"ERROR: refusing to stage into {args.stage_dir} -- resolves under a live runtime config root. "
            "harness-project is dry-run/staging only.",
            file=sys.stderr,
        )
        return 2

    try:
        book = load_book(args.book)
        validate_book(book)
    except HarnessBookError as exc:
        print(f"ERROR: harness-book validation failed (fail-closed, nothing written): {exc}", file=sys.stderr)
        return 2

    if args.check_only:
        print(f"OK: {args.book} validates ({len(book['harnesses'])} harnesses)")
        return 0

    manifest = project(book, args.stage_dir)
    print(f"OK: staged {len(manifest['files'])} file(s) under {args.stage_dir} (hash={manifest['generated_from_hash']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
