#!/usr/bin/env python3
"""PO / Goose worktime completion gate, Arthur 2026-11-18 08:07.

This is an owner-local, read-only JSON validator. Every run must execute its
mainline and all user-triggered sidelines. worktime.residual is external-only,
with a live Thread SHA/MID or Human WPT page receipt. The local seat's own tasks
must be completed in the same worktime, never declared residual.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

HEX64 = re.compile(r"[0-9a-f]{64}\Z")
MID = re.compile(r"[0-9a-f]{64}\Z")
WPTID = re.compile(r"[0-9a-f]{8}-[0-9a-f-]{27,}\Z")

def validate(doc: dict, seat: str) -> list[str]:
    failures: list[str] = []
    if not isinstance(doc, dict) or doc.get("schema") != "bh/worktime-mainline-sideline-residual/v1":
        return ["SCHEMA"]
    if doc.get("seat") != seat:
        failures.append("SEAT_MISMATCH")
    if not isinstance(doc.get("round"), str) or not doc["round"]:
        failures.append("ROUND_ID")
    for group in ("mainline", "sidelines"):
        tasks = doc.get(group)
        if not isinstance(tasks, list) or not tasks:
            failures.append(group.upper()+"_EMPTY")
            continue
        ids = set()
        for task in tasks:
            if not isinstance(task, dict):
                failures.append(group.upper()+"_TASK_SHAPE")
                continue
            key = task.get("id")
            if not isinstance(key, str) or not key or key in ids:
                failures.append(group.upper()+"_TASK_ID")
            ids.add(key)
            if task.get("state") != "COMPLETED":
                failures.append(group.upper()+"_INCOMPLETE:"+str(key))
            if not isinstance(task.get("evidence"), str) or len(task["evidence"]) < 8:
                failures.append(group.upper()+"_EVIDENCE:"+str(key))
    own = doc.get("own_unfinished")
    if own != []:
        failures.append("SELF_UNFINISHED:"+str(own)[:140])
    residual = doc.get("worktime.residual")
    if not isinstance(residual,list):
        failures.append("RESIDUAL_SHAPE")
    else:
        for idx, item in enumerate(residual):
            if not isinstance(item,dict):
                failures.append("RESIDUAL_ITEM_SHAPE:"+str(idx));continue
            key=str(item.get("id", idx))
            if item.get("external_owner") in (None, "", seat):
                failures.append("SELF_OR_MISSING_OWNER:"+key)
            if item.get("state") != "EXTERNAL_AWAITING":
                failures.append("RESIDUAL_STATE:"+key)
            if not isinstance(item.get("requires_external_capability"), str) or len(item["requires_external_capability"])<12:
                failures.append("RESIDUAL_EXTERNAL_REASON:"+key)
            route = item.get("route")
            if not isinstance(route,dict):
                failures.append("RESIDUAL_ROUTE_MISSING:"+key);continue
            if route.get("kind")=="THREAD":
                if route.get("target")!=item.get("external_owner") or not MID.fullmatch(str(route.get("message_id",""))) or not HEX64.fullmatch(str(route.get("source_sha256",""))):
                    failures.append("RESIDUAL_THREAD_RECEIPT:"+key)
            elif route.get("kind")=="HUMAN_WPT":
                if item.get("external_owner")!="Arthur" or not WPTID.fullmatch(str(route.get("page_id",""))) or route.get("readback")!="PASS":
                    failures.append("RESIDUAL_HUMAN_WPT_RECEIPT:"+key)
            else:
                failures.append("RESIDUAL_ROUTE_KIND:"+key)
            if not isinstance(item.get("next_receipt"),str) or len(item["next_receipt"])<8:
                failures.append("RESIDUAL_NEXT_RECEIPT:"+key)
    if doc.get("heron_audit",{}).get("state")!="COMPLETED":
        failures.append("HERON_AUDIT_NOT_COMPLETED")
    if not isinstance(doc.get("heron_audit",{}).get("evidence"),str):
        failures.append("HERON_AUDIT_EVIDENCE")
    return failures

def main(argv=None):
    ap=argparse.ArgumentParser()
    ap.add_argument("--seat",required=True)
    ap.add_argument("--manifest",type=Path,required=True)
    a=ap.parse_args(argv)
    try:
        document=json.loads(a.manifest.read_text(encoding="utf-8"))
    except (ValueError,OSError) as e:
        print(json.dumps({"state":"FAIL","errors":["MANIFEST_READ:"+str(e)[:120]]},ensure_ascii=False))
        return 2
    faults=validate(document,a.seat)
    out={"schema":"bh/worktime-tail-validation/v1","state":"FAIL" if faults else "PASS","seat":a.seat,"round":document.get("round"),"mainline":len(document.get("mainline") or []),"sidelines":len(document.get("sidelines") or []),"external_residual":len(document.get("worktime.residual") or []),"self_residual":len(document.get("own_unfinished") or []),"errors":faults,"manifest_sha256":hashlib.sha256(a.manifest.read_bytes()).hexdigest()}
    print(json.dumps(out,ensure_ascii=False))
    return 1 if faults else 0

if __name__=="__main__":
    raise SystemExit(main())
