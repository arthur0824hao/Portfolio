#!/usr/bin/env python3
"""wag-doctor-recheck-snapshot.py — WAG doctor/external-review recheck suppression comparator.

Finch.BH.WAGEventDrivenRecheckSuppression.20260717 (Arthur-approved policy, memory 42223, routed from
Woodpecker's mem42220 observation): WAG/doctor-dispatch should suppress a repeat external-review recheck
when nothing in the dispatched subtree(s) has changed since the LAST recheck (no status transition, no
new evidence_path/git_commit, no new receipt reference). Re-dispatch is event-driven: fire only when
something actually changes, never on a fixed cadence regardless of state.

Concrete trigger: Aster.BH.WPTTicketClaimPoolRollout.20260716 was dispatched to Woodpecker for two
consecutive external-review pulses while all four child WPTs were confirmed owner-deferred WIP (not
dead-baton, not stuck) — both dives found the SAME state and produced zero new evidence. The generic
blocked-workset debounce in signal-proc.sh (workset-id + block-class hash, 1h backstop —
`blocked_workset_resuppress_seconds`) still force-refires every hour regardless of whether the reviewed
subtree's actual content changed; it was never designed to distinguish "still the same WIP" from "new
evidence landed".

This nerve computes a content hash ("last-checked snapshot") over the FULL descendant subtree of every
WPT id in a doctor's directed workset: per-node (status, evidence_path, git_commit, receipt_target). A
root id that disappears from the board (pruned/done-swept) is itself treated as a state CHANGE, not
silently ignored. signal-proc.sh calls this ONLY for tier=外審 (doctor/external-reviewer) seats inside
the existing fully_blocked branch, comparing the returned hash against the seat's stored last-checked
hash and suppressing the pane delivery when unchanged (skip-and-log-quiet) — replacing the coarse
workset+classes hash's 1h forced-refire with a genuine content-based, no-cadence-backstop comparator for
doctor tier ONLY. All other tiers keep the pre-existing generic debounce untouched.

`bh wag-doctor-recheck-snapshot.py <workset-csv> [--tsv PATH] [--json] [--self-test]`
Owner: Finch (BH/WAG).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "wpt"))
from wpt_reader import read_wpt_rows  # noqa: E402

WORK = os.environ.get("WORK_ROOT", __import__("os").path.expanduser("~/Work"))
# WAG_WPT_TSV mirrors wag-workset-block-classify.py's own override (both comparators must read the
# IDENTICAL board — the caller in signal-proc.sh passes the same `${wpt:-default}` to both, so the
# fully_blocked classification and this content snapshot are never computed from two different TSVs).
DEFAULT_TSV = os.environ.get(
    "WAG_WPT_TSV", os.path.join(WORK, ".bh/sentinel-state/aster-active-plans.tsv"))


def subtree_snapshot(workset_ids: list[str], rows: list[dict]) -> dict:
    """Return {hash, node_count, missing} for the UNION of full descendant subtrees rooted at each id
    in workset_ids (root included). `missing` lists root ids not found on the board at all (pruned as
    done, or a typo) — a root going missing is itself a state CHANGE (the row closed+left the board),
    never silently treated as "unchanged"."""
    by_id = {r["id"]: r for r in rows}
    kids: dict[str, list[dict]] = {}
    for r in rows:
        kids.setdefault(r.get("parent") or "", []).append(r)

    seen: set[str] = set()
    entries: list[tuple[str, str, str, str, str]] = []
    missing: list[str] = []
    for root_id in workset_ids:
        root = by_id.get(root_id)
        if root is None:
            missing.append(root_id)
            continue
        stack = [root]
        while stack:
            n = stack.pop()
            nid = n.get("id") or ""
            if not nid or nid in seen:
                continue
            seen.add(nid)
            entries.append((
                nid,
                (n.get("status") or "").strip().lower(),
                (n.get("evidence_path") or "").strip(),
                (n.get("git_commit") or "").strip(),
                (n.get("receipt_target") or "").strip(),
            ))
            stack.extend(kids.get(nid, []))

    canon = sorted(entries) + [("__missing__", m, "", "", "") for m in sorted(missing)]
    h = hashlib.sha256(json.dumps(canon, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    return {"hash": h, "node_count": len(entries), "missing": sorted(missing)}


def _parse_workset(csv: str) -> list[str]:
    return [w.strip() for w in (csv or "").split(",") if w.strip() and w.strip().lower() != "none"]


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return 0 if _self_test() else 1
    args = [a for a in argv if not a.startswith("-")]
    tsv = DEFAULT_TSV
    if "--tsv" in argv:
        tsv = argv[argv.index("--tsv") + 1]
    if not args:
        print("usage: wag-doctor-recheck-snapshot.py <workset-csv> [--tsv PATH] [--json] [--self-test]",
              file=sys.stderr)
        return 2
    rows = read_wpt_rows(tsv)
    res = subtree_snapshot(_parse_workset(args[0]), rows)
    if "--json" in argv:
        print(json.dumps(res, ensure_ascii=False))
    else:
        print(res["hash"])
    return 0


def _self_test() -> bool:
    import tempfile

    fail = 0
    cols = ["id", "parent", "label", "stage", "current", "total", "status", "owner", "writer", "agent",
             "complaint_reason", "appeal_to", "evidence_path", "git_commit", "receipt_target", "tag",
             "depends_on", "condition"]

    def _row(rid, parent, status, ep="", gc="", rt=""):
        r = [""] * len(cols)
        r[0], r[1], r[6], r[12], r[13], r[14] = rid, parent, status, ep, gc, rt
        return "\t".join(r) + "\n"

    def _mk(body: str) -> str:
        d = tempfile.mkdtemp()
        p = os.path.join(d, "wpt.tsv")
        Path(p).write_text("# " + "\t".join(cols) + "\n" + body, encoding="utf-8")
        return p

    base = (_row("Root.A", "", "active") + _row("Root.A.C1", "Root.A", "active")
            + _row("Root.A.C2", "Root.A", "active"))
    rows1 = read_wpt_rows(_mk(base))
    s1 = subtree_snapshot(["Root.A"], rows1)
    rows2 = read_wpt_rows(_mk(base))
    s2 = subtree_snapshot(["Root.A"], rows2)
    if s1["hash"] != s2["hash"]:
        print(f"FAIL: identical subtree produced different hashes: {s1} vs {s2}"); fail = 1
    if s1["node_count"] != 3:
        print(f"FAIL: node_count={s1['node_count']}, want 3 (root+2 children)"); fail = 1

    # a child's status flip + a new evidence_path lands → hash MUST change (genuine progress)
    changed = (_row("Root.A", "", "active") + _row("Root.A.C1", "Root.A", "done", ep="path/x")
               + _row("Root.A.C2", "Root.A", "active"))
    rows3 = read_wpt_rows(_mk(changed))
    s3 = subtree_snapshot(["Root.A"], rows3)
    if s3["hash"] == s1["hash"]:
        print("FAIL: status transition + new evidence_path did not change the hash"); fail = 1

    # a bare new git_commit on an otherwise status-unchanged child → hash MUST change
    ev = (_row("Root.A", "", "active") + _row("Root.A.C1", "Root.A", "active", gc="abc123")
          + _row("Root.A.C2", "Root.A", "active"))
    rows4 = read_wpt_rows(_mk(ev))
    s4 = subtree_snapshot(["Root.A"], rows4)
    if s4["hash"] == s1["hash"]:
        print("FAIL: new git_commit on unchanged-status child did not change the hash"); fail = 1

    # a root that disappears (pruned/done-swept) is a change, never silently ignored
    s5 = subtree_snapshot(["Root.A", "Root.Gone"], rows1)
    if "Root.Gone" not in s5["missing"]:
        print("FAIL: missing root id not reported"); fail = 1
    if s5["hash"] == s1["hash"]:
        print("FAIL: an extra missing root must change the hash vs its absence"); fail = 1

    # genuinely owner-deferred WIP (status stays 'active', no evidence, tick after tick) → hash stable
    rows6 = read_wpt_rows(_mk(base))
    s6a = subtree_snapshot(["Root.A"], rows6)
    s6b = subtree_snapshot(["Root.A"], rows6)
    if s6a["hash"] != s6b["hash"]:
        print("FAIL: unchanged owner-deferred WIP subtree must be stable across repeated checks"); fail = 1

    print("WAG-DOCTOR-RECHECK-SNAPSHOT-SELFTEST", "FAILED" if fail else "PASS")
    return fail == 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
