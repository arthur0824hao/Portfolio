#!/usr/bin/env python3
"""bh cluster-primary: inspect, authenticated passive voter, acquire or renew.

Acquire/renew are explicit owner cutover operations, never automatic failover
before every write sink is deployed with term fencing. No daemon is installed.
"""
import argparse
import hashlib
import os
import json
from pathlib import Path
import sys

from cluster_primary import (QuorumError, acquire, clock, collect, config_for,
                             digest, encode, node, pointer_path, tick, vote,
                             bind_selected_write, bind_sink_write)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-root", type=Path, default=Path(__file__).resolve().parents[3])
    parser.add_argument("--config", type=Path)
    sub = parser.add_subparsers(dest="op", required=True)
    sub.add_parser("inspect")
    sub.add_parser("voter")
    sub.add_parser("tick")
    sub.add_parser("sink-check")
    for op in ("acquire", "renew"):
        command = sub.add_parser(op)
        command.add_argument("--expect-primary-sha256", required=True)
        command.add_argument("--holder", required=True)
        command.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        work = args.work_root.resolve()
        config = (None if args.op in {"sink-check", "tick"} else
                  json.loads(args.config.read_bytes()) if args.config else config_for(work))
        if args.op == "voter":
            raw = sys.stdin.buffer.read(65537)
            if len(raw) > 65536:
                raise QuorumError("REQUEST_BUDGET")
            result = vote(config, json.loads(raw))
        elif args.op == "sink-check":
            if args.config:
                raise QuorumError("SINK_USES_CANONICAL_CONFIG_ONLY")
            term, holder = os.environ.get("BH_PRIMARY_TERM"), os.environ.get("BH_PRIMARY_HOLDER")
            if term is None and holder is None:
                if bind_selected_write(work) is not None:
                    raise QuorumError("CARRIED_PRIMARY_BINDING_REQUIRED")
            else:
                if not term or not term.isascii() or not term.isdecimal() or str(int(term)) != term or not holder:
                    raise QuorumError("CARRIED_PRIMARY_BINDING_INVALID")
                bind_sink_write(work, term=int(term), holder=holder).check()
            result = {"state": "SINK_WRITE_ALLOWED"}
        elif args.op == "inspect":
            path = pointer_path(work)
            result = {"schema": "bh/cluster-quorum-inspection/v1", "node": node(),
                      "primary": json.loads(path.read_bytes()),
                      "primary_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                      "clock": clock(), "electorate_sha256": digest(config),
                      "voters": collect(work, config, {"op": "observe", "electorate_sha256": digest(config)}),
                      "mutated_primary": False}
        elif args.op == "tick":
            if args.config:
                raise QuorumError("TICK_USES_CANONICAL_CONFIG_ONLY")
            result = tick(work)
        else:
            if args.config:
                raise QuorumError("CANDIDATE_USES_CANONICAL_CONFIG_ONLY")
            if not args.apply:
                result = {"state": "DRY_RUN", "op": args.op, "holder": args.holder,
                          "mutated_primary": False, "prerequisite": "all sink fences deployed; exact owner cutover"}
            else:
                result = acquire(work, expected_sha256=args.expect_primary_sha256,
                                 holder=args.holder, renew=args.op == "renew")
        sys.stdout.buffer.write(encode(result))
        return 0
    except (QuorumError, OSError, ValueError, KeyError) as exc:
        print(json.dumps({"state": "REFUSED", "reason": str(exc)}))
        return 75


if __name__ == "__main__":
    raise SystemExit(main())
