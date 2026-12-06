#!/usr/bin/env python3
# BH-PAT-KNOWN-POSITIVE-CMD: bh capabilities self-test
"""bh.capabilities — a read-only, MEASURED manifest of which BH organs an external Advisor can
actually reach right now.

Requested by the Doctor-Advisor via Arthur, 2026-08-19, in these words:

    目前最大的 friction 不是 BH 沒做功能，而是 ChatGPT 這側無法快速區分：
        程式碼存在 ≠ gateway 已部署 ≠ transport 已接通 ≠ Advisor 已授權 ≠ 這個 chat 能直接 call

★ That is the whole design constraint, and this file exists because BH currently fails it in a
specific way worth naming. `.bh/config/bh-mem-gateway-authz.yaml` is a careful, fail-closed authz
policy — written for a consumer that DOES NOT EXIST. There is no gateway script, no registry entry,
no process, no cron. From the outside, a repo containing an access-control file for an organ is
almost indistinguishable from a repo where that organ is deployed and access-controlled. This tool
makes those two distinguishable, by refusing to read a config file as evidence of a running thing.

## The four states, and what each one REQUIRES as evidence

    ABSENT            no implementation artifact at all
    SOURCE_ONLY       an implementation exists in the tree            (file present)
    DEPLOYED          it is reachable on this host                    (registered AND executes)
    RELAY_LIVE        an external principal's request was consumed    (a typed reply exists)
    DIRECT_TOOL_LIVE  the external chat can call it without a relay   (a live transport)

Each state must be EARNED by an observation. A state is never taken from a declaration, a config
file, a commit message, or an issue that says the work is done. The ladder is monotone: a higher
state requires everything the lower ones required, because "deployed" while unexecutable and
"relay live" with nothing ever consumed are both shapes I have shipped before.

## What this deliberately does NOT do

No credential read, no network write, no provider call, no state mutation. It answers "what is
true right now", and the honest answer today is mostly "less than the issues imply".
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BH_ROOT = Path(__file__).resolve().parents[2]
WORK_ROOT = Path(os.environ.get("WORK_ROOT") or BH_ROOT.parent)

STATES = ["ABSENT", "SOURCE_ONLY", "DEPLOYED", "RELAY_LIVE", "DIRECT_TOOL_LIVE"]

MEM_REQUEST_ID = "BH-MEM-NCS-ADVISOR-20260819T0237P0800-READONLY-001"
MEM_REQUEST_SCHEMA = "bh-mem-advisor-request/v1"
MEM_RESPONSE_SCHEMA = "bh-mem-advisor-response/v1"
MEM_OPERATIONS = ("search", "get", "remember", "touch", "history", "supersede", "link")


def _run(cmd: list[str], timeout: int = 25) -> tuple[int, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=str(WORK_ROOT))
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:  # timeout, missing binary, anything
        return 127, f"{type(e).__name__}: {e}"


def _registry_names() -> set[str]:
    """Names actually registered, read from the registry file rather than assumed."""
    try:
        import yaml
        d = yaml.safe_load((BH_ROOT / "registry" / "bh-subcommands.yaml").read_text(encoding="utf-8"))
        return {e.get("name") for e in (d or {}).get("entries", []) if isinstance(e, dict)}
    except Exception:
        return set()


def _tracked(rel: str) -> bool:
    """Is this path tracked in git? Cheaper and safer than walking NFS, and it also answers
    'is it canon' rather than 'did something leave a file here'."""
    rc, _ = _run(["git", "ls-files", "--error-unmatch", rel])
    return rc == 0


def _json_payloads(body: str) -> list[dict]:
    """Extract structured payloads without treating prose as a typed response."""
    payloads: list[dict] = []
    for block in re.findall(r"```(?:json|JSON)?\s*(.*?)```", body or "", flags=re.DOTALL):
        try:
            value = json.loads(block.strip())
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(value, dict):
            payloads.append(value)
    return payloads


def _field_values(body: str, key: str) -> list[object]:
    values: list[object] = []
    for payload in _json_payloads(body):
        if key in payload:
            values.append(payload[key])
    pattern = re.compile(rf"^\s*{re.escape(key)}\s*(?::|=)\s*(.*?)\s*$", re.IGNORECASE)
    for line in (body or "").splitlines():
        match = pattern.match(line)
        if not match:
            continue
        raw = match.group(1).strip().rstrip(",")
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in '\"\'':
            raw = raw[1:-1]
        cleaned = raw.strip("`").strip()
        try:
            parsed = json.loads(cleaned)
        except (json.JSONDecodeError, TypeError):
            parsed = None
        values.append(parsed if isinstance(parsed, (dict, list)) else cleaned)
    return values


def _field_value(body: str, key: str) -> object | None:
    values = _field_values(body, key)
    return values[0] if values else None


def _has_schema(body: str, schema: str) -> bool:
    return any(str(value).strip("`\\\"'").strip() == schema for value in _field_values(body, "schema"))


def _has_field(body: str, key: str) -> bool:
    return _field_value(body, key) is not None


def _bool_field(body: str, key: str) -> bool:
    value = _field_value(body, key)
    return str(value).strip().lower() in {"1", "true", "yes"}


def _as_list(value: object | None) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str):
        text = value.strip().strip("[]")
        return [item.strip(" `\\\"'") for item in re.split(r"[,|]", text) if item.strip(" `\\\"'")]
    return []


def _response_facts(body: str) -> dict:
    """Read capability facts only from an accepted typed response payload."""
    operations: dict[str, bool] = {name: False for name in MEM_OPERATIONS}
    raw_ops = _field_value(body, "supported_operations")
    if isinstance(raw_ops, dict):
        for name in operations:
            operations[name] = raw_ops.get(name) is True
    else:
        raw_ops = _field_value(body, "operations")
        for name in _as_list(raw_ops):
            if name in operations:
                operations[name] = True
    readable = _as_list(_field_value(body, "readable_scopes"))
    writable = _as_list(_field_value(body, "writable_scopes"))
    if not readable:
        scope = _field_value(body, "scope")
        if scope:
            readable = _as_list(scope)
    principal = _field_value(body, "authenticated_transport_principal")
    if principal is None:
        principal = _field_value(body, "auth_principal")
    return {
        "supported_operations": operations,
        "readable_scopes": readable,
        "writable_scopes": writable,
        "auth_principal": str(principal).strip() if principal else "",
        "principal_exercised": _bool_field(body, "principal_exercised"),
    }


def _comment_summary(comment: dict | None) -> dict | None:
    if not comment:
        return None
    return {
        "id": str(comment.get("id", "")),
        "created_at": str(comment.get("created_at", "")),
        "author": str(comment.get("author", "")),
    }


def _typed_response_verdict(comment: dict, request_id: str, request_author: str) -> dict:
    body = str(comment.get("body") or "")
    reasons: list[str] = []
    request_id_present = request_id in body
    author_distinct = str(comment.get("author") or "").strip().lower() != request_author.strip().lower()
    schema_present = _has_schema(body, MEM_RESPONSE_SCHEMA)
    typed_fields_present = _has_field(body, "status") and _has_field(body, "correlation_id")
    if not request_id_present:
        reasons.append("reply-body-missing-request-id")
    if not author_distinct:
        reasons.append("reply-author-equals-request-author")
    if not schema_present:
        reasons.append("reply-missing-typed-response-schema")
    if not typed_fields_present:
        reasons.append("reply-missing-typed-response-fields")
    return {
        "accepted": not reasons,
        "request_id_present": request_id_present,
        "author_distinct": author_distinct,
        "typed_response_schema": schema_present and typed_fields_present,
        "rejection_reasons": reasons,
        "facts": _response_facts(body),
    }


def _is_typed_request(comment: dict, request_id: str) -> bool:
    body = str(comment.get("body") or "")
    return request_id in body and _has_schema(body, MEM_REQUEST_SCHEMA) and _field_value(body, "request_id") == request_id


def _correlate_comments(comments: list[dict], request_id: str = MEM_REQUEST_ID) -> dict:
    """Require request identity, distinct author, and a typed response before consumption."""
    ordered = sorted(comments, key=lambda item: (str(item.get("created_at", "")), str(item.get("id", ""))))
    matching = [item for item in ordered if request_id in str(item.get("body") or "")]
    typed_requests = [item for item in matching if _is_typed_request(item, request_id)]
    request = typed_requests[0] if typed_requests else (matching[0] if matching else None)
    request_valid = bool(request and _is_typed_request(request, request_id))
    if not request:
        return {
            "accepted": False, "request_comment": None, "request_schema_valid": False,
            "reply_after_request": None, "valid_reply": None, "candidate_replies": [],
            "rejection_reasons": ["request-not-found"],
        }
    request_key = (str(request.get("created_at", "")), str(request.get("id", "")))
    after = [item for item in ordered if (str(item.get("created_at", "")), str(item.get("id", ""))) > request_key]
    # Every post-request comment is a candidate observation. A missing request id is itself a
    # negative result; filtering those comments out would erase the exact failure this predicate
    # exists to expose. The final acceptance still requires all three correlation predicates.
    candidates = after[:100]
    verdicts: list[dict] = []
    valid_reply = None
    for candidate in candidates:
        verdict = _typed_response_verdict(candidate, request_id, str(request.get("author") or ""))
        verdicts.append({"comment": _comment_summary(candidate), **{k: v for k, v in verdict.items() if k != "facts"}})
        if verdict["accepted"] and valid_reply is None:
            valid_reply = {"comment": candidate, "verdict": verdict}
    rejection_reasons: list[str] = []
    if not request_valid:
        rejection_reasons.append("request-missing-typed-request-schema")
    if not candidates:
        rejection_reasons.append("no-post-request-response-candidate")
    for verdict in verdicts:
        for reason in verdict.get("rejection_reasons", []):
            if reason not in rejection_reasons:
                rejection_reasons.append(reason)
    return {
        "accepted": bool(request_valid and valid_reply),
        "request_comment": _comment_summary(request),
        "request_schema_valid": request_valid,
        "reply_after_request": verdicts[0]["comment"] if verdicts else None,
        "valid_reply": ({"comment": _comment_summary(valid_reply["comment"]),
                         "facts": valid_reply["verdict"]["facts"]} if valid_reply else None),
        "candidate_replies": verdicts,
        "rejection_reasons": rejection_reasons,
    }


def _read_github_comments(issue: int = 872) -> list[dict]:
    rc, output = _run([
        "gh", "api", f"repos/arthur0824hao/Work/issues/{issue}/comments?per_page=100",
        "--paginate", "--jq",
        ".[] | {id, created_at, author: .user.login, body: .body} | @json",
    ], timeout=60)
    if rc != 0:
        return []
    comments: list[dict] = []
    for line in output.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            comments.append(item)
    return comments


def _relay_internal_consistency(state: str, operations: dict[str, bool], readable: list[str],
                                writable: list[str], principal_exercised: bool) -> list[str]:
    if state != "RELAY_LIVE":
        return []
    violations: list[str] = []
    if not any(operations.values()):
        violations.append("supported_operations_empty")
    if not readable and not writable:
        violations.append("scopes_empty")
    if not principal_exercised:
        violations.append("auth_principal_never_exercised")
    return violations


def _state_after_relay_check(base_state: str, correlated: bool, operations: dict[str, bool],
                             readable: list[str], writable: list[str], principal_exercised: bool) -> tuple[str, list[str]]:
    candidate = "RELAY_LIVE" if correlated and base_state == "DEPLOYED" else base_state
    violations = _relay_internal_consistency(candidate, operations, readable, writable, principal_exercised)
    return (base_state if violations else candidate), violations


def probe_bh_mem() -> dict:
    reg = _registry_names()
    evidence: list[str] = []

    # --- SOURCE_ONLY? Is there any gateway IMPLEMENTATION (not a policy file)? -----------------
    rc, out = _run(["git", "ls-files"])
    tracked = out.splitlines() if rc == 0 else []
    gateway_impl = [p for p in tracked
                    if ("mem" in p.lower() and "gateway" in p.lower())
                    and not p.endswith((".yaml", ".yml", ".md", ".json"))]
    authz_policy = [p for p in tracked if p.endswith("bh-mem-gateway-authz.yaml")]

    # --- DEPLOYED? bh.memory itself, for BH seats, on this host --------------------------------
    mem_registered = "memory" in reg
    rc_mem, out_mem = _run(["bh", "memory", "search", "capability manifest"], timeout=60)
    mem_executes = rc_mem == 0 and len(out_mem.strip()) > 0

    # --- RELAY_LIVE? Did an external principal's request get a correlated typed reply? ----------
    # Measured against the real issue thread, not against our notes about it. A comment-after-
    # request is only a candidate; it is not consumption evidence.
    req_id = MEM_REQUEST_ID
    correlation = _correlate_comments(_read_github_comments(), req_id)
    request_comment = correlation["request_comment"]
    reply_after_request = correlation["reply_after_request"]
    valid_reply = correlation["valid_reply"]

    # --- consumer liveness: is anything even capable of consuming? -----------------------------
    consumer_registered = any(n and "mem" in n and "gateway" in n for n in reg)
    rc_ps, out_ps = _run(["ps", "-eo", "cmd"])
    consumer_running = any(("mem-gateway" in l or "mem_gateway" in l) for l in out_ps.splitlines())

    # --- derive the state, monotonically ------------------------------------------------------
    if gateway_impl:
        base_state = "SOURCE_ONLY"
        evidence.append(f"gateway implementation tracked: {gateway_impl}")
    else:
        base_state = "ABSENT"
        evidence.append("no gateway implementation is tracked in git — only policy/doc files")
    if authz_policy:
        evidence.append(
            f"★ an authz POLICY exists ({authz_policy[0]}) but a policy is not a consumer; "
            "it is counted as evidence of intent, never of deployment")
    if base_state != "ABSENT" and consumer_registered and consumer_running:
        base_state = "DEPLOYED"

    default_operations = {name: False for name in MEM_OPERATIONS}
    response_facts = (valid_reply or {}).get("facts") or {}
    operations = response_facts.get("supported_operations") or default_operations
    readable_scopes = list(response_facts.get("readable_scopes") or [])
    writable_scopes = list(response_facts.get("writable_scopes") or [])
    principal_exercised = bool(response_facts.get("principal_exercised"))
    state, consistency_violations = _state_after_relay_check(
        base_state, bool(correlation["accepted"]), operations, readable_scopes,
        writable_scopes, principal_exercised,
    )

    if state == "ABSENT":
        blocker = ("NO_CONSUMER_EXISTS — the authz policy authorises arthur0824hao-Advisor "
                   "correctly, and nothing reads the issue thread to act on it. This is not a "
                   "poller that is down and not an authz refusal: the component was never written.")
    elif state == "SOURCE_ONLY":
        blocker = "NOT_DEPLOYED — implementation is in the tree but not registered/running here."
    elif state == "DEPLOYED":
        blocker = ("RELAY_NOT_ESTABLISHED — no correlated typed response satisfied request-id, "
                   "distinct-author, and response-schema checks.")
    elif state == "RELAY_LIVE":
        blocker = "NO_DIRECT_TRANSPORT — reachable only via the GitHub relay, not as a chat tool."
    else:
        blocker = None
    if consistency_violations:
        blocker = "RELAY_LIVE_REJECTED_INTERNAL_INCONSISTENCY: " + ", ".join(consistency_violations)

    auth_principal = response_facts.get("auth_principal") or "arthur0824hao-Advisor (authorised in policy; never exercised)"
    ncs_status = ("CONSUMED" if state == "RELAY_LIVE" else
                  "NOT_CONSUMED" if request_comment else "REQUEST_NOT_FOUND")

    return {
        "organ": "bh.mem",
        "state": state,
        "transport": "GITHUB_RELAY (designed)" if authz_policy else "NONE",
        "supported_operations": operations,
        "auth_principal": auth_principal,
        "advisor_identity_contract": "GitHub comment author on arthur0824hao/Work, fail-closed",
        "read_write_scope": {"readable_scopes": readable_scopes, "writable_scopes": writable_scopes},
        "policy_generation": authz_policy[0] if authz_policy else None,
        "last_end_to_end_ncs": {
            "request_id": req_id,
            "request_comment": request_comment,
            "reply_after_request": reply_after_request,
            "valid_typed_reply": (valid_reply or {}).get("comment"),
            "status": ncs_status,
            "correlation": {
                "accepted": bool(correlation["accepted"]),
                "request_schema_valid": bool(correlation["request_schema_valid"]),
                "candidate_replies": correlation["candidate_replies"],
                "rejection_reasons": correlation["rejection_reasons"],
                "required": ["reply_contains_request_id", "author_distinct_from_requester", "typed_response_schema"],
            },
        },
        "current_blocker": blocker,
        "degraded_mode": None,
        "internal_consistency": {
            "ok": not consistency_violations,
            "violations": consistency_violations,
            "principal_exercised": principal_exercised,
        },
        "internal_bh_side": {
            # ★ kept separate on purpose: bh.memory works fine for BH seats. Folding that into the
            # advisor-facing state is exactly how "the organ is live" comes to mean two things.
            "registered": mem_registered,
            "executes_on_this_host": mem_executes,
        },
        "evidence": evidence,
    }


def probe_bh_action() -> dict:
    reg = _registry_names()
    evidence = []
    impl = ".bh/scripts/core/bh-action-consume.py"
    has_impl = _tracked(impl)
    registered = "action-consume" in reg
    rc, out = _run(["bh", "action-consume", "self-test"], timeout=90)
    executes = rc == 0 and "self-test" in out

    state = "ABSENT"
    if has_impl:
        state = "SOURCE_ONLY"
        evidence.append(f"tracked: {impl}")
    if has_impl and registered and executes:
        state = "DEPLOYED"
        evidence.append("registered AND `bh action-consume self-test` exits 0 on this host")
    elif has_impl and registered and not executes:
        evidence.append("★ registered but does not execute here — registration is not deployment")

    return {
        "organ": "bh.action",
        "state": state,
        "transport": "LOCAL_CLI + GITHUB_CARRIER (issue/PR body)",
        "supported_action_classes": {
            "bh-cross-seat-action-packet/v1": "parse/classify/fresh-bind/dedupe/receipt — "
                                              "execution is handed to a seat, never claimed",
            "bh-bounded-action-plan-v1": "delegated to BH-BAE (closed verb set, no shell)",
        },
        "receipt_contract": "20 typed fields, all required; a missing field is refused",
        "auth_principal": "the operating seat's own credentials; no advisor principal",
        "advisor_identity_contract": None,
        "read_write_scope": {"readable_scopes": ["public github"], "writable_scopes": []},
        "policy_generation": None,
        "last_end_to_end_ncs": {
            "carrier": "arthur0824hao/Work#894",
            "result": "PASS",
            "note": "consumed by a SEAT following the carrier, not by an advisor calling a tool",
        },
        "current_blocker": ("NO_ADVISOR_PRINCIPAL — an advisor cannot invoke this; it is a seat-side "
                            "CLI. Nothing accepts an advisor-authored request and executes it."),
        "degraded_mode": None,
        "evidence": evidence,
    }


def build() -> dict:
    rc, head = _run(["git", "rev-parse", "HEAD"])
    rc2, branch = _run(["git", "rev-parse", "--abbrev-ref", "HEAD"])
    return {
        "schema": "bh-advisor-capabilities/v1",
        "observed_from": {
            "host": os.uname().nodename,
            "work_root": str(WORK_ROOT),
            "runtime_commit": head.strip() if rc == 0 else None,
            "runtime_branch": branch.strip() if rc2 == 0 else None,
        },
        "state_ladder": STATES,
        "state_ladder_contract": (
            "Every state must be earned by an observation made at read time. A config file, a "
            "commit message, an issue saying the work is done, and a registry entry are NOT "
            "evidence of a running thing."
        ),
        "organs": {"bh.mem": probe_bh_mem(), "bh.action": probe_bh_action()},
    }


def self_test() -> int:
    passed, failed = [], []

    def check(name, ok, detail=""):
        (passed if ok else failed).append(name)
        print(f"  {'ok  ' if ok else 'FAIL'} {name}" + (f" — {detail}" if not ok and detail else ""))

    m = build()
    check("schema/is bh-advisor-capabilities/v1", m["schema"] == "bh-advisor-capabilities/v1")
    check("organs/both organs reported", set(m["organs"]) == {"bh.mem", "bh.action"})
    for k, o in m["organs"].items():
        check(f"{k}/state is on the ladder", o["state"] in STATES, o["state"])
        # ★ the load-bearing invariant: anything short of the top must NAME its blocker.
        check(f"{k}/★ a non-top state carries a concrete blocker",
              o["state"] == "DIRECT_TOOL_LIVE" or bool(o.get("current_blocker")),
              "a manifest that reports a gap without naming it is the friction it exists to remove")
    mem = m["organs"]["bh.mem"]
    # ★ regression guard for the specific trap this tool was built for.
    check("bh.mem/★ an authz policy alone must NOT reach DEPLOYED",
          not (mem["state"] in ("DEPLOYED", "RELAY_LIVE", "DIRECT_TOOL_LIVE")
               and not any("implementation tracked" in e for e in mem["evidence"])),
          "a policy file was allowed to imply a running gateway")
    check("bh.mem/internal state is reported separately from advisor-facing state",
          "internal_bh_side" in mem,
          "bh.memory working for BH seats must not be reported as advisor access")
    check("bh.mem/advisor-facing operations are all false while state is below RELAY_LIVE",
          mem["state"] in ("RELAY_LIVE", "DIRECT_TOOL_LIVE")
          or not any(mem["supported_operations"].values()))
    ncs = mem["last_end_to_end_ncs"]
    required = {"reply_contains_request_id", "author_distinct_from_requester", "typed_response_schema"}
    check("bh.mem/correlation exposes all three acceptance predicates",
          required <= set(ncs.get("correlation", {}).get("required", [])))
    check("bh.mem/RELAY_LIVE requires correlated response and internal consistency",
          mem["state"] != "RELAY_LIVE"
          or (ncs["correlation"].get("accepted") and mem["internal_consistency"].get("ok")))
    mutant_state, mutant_violations = _state_after_relay_check(
        "DEPLOYED", True, {name: False for name in MEM_OPERATIONS}, [], [], False
    )
    check("bh.mem/known-negative internal inconsistency cannot be RELAY_LIVE",
          mutant_state != "RELAY_LIVE"
          and set(mutant_violations) == {"supported_operations_empty", "scopes_empty", "auth_principal_never_exercised"})
    act = m["organs"]["bh.action"]
    check("bh.action/reports a state", act["state"] in STATES, act["state"])

    total = len(passed) + len(failed)
    print(f"\nbh-capabilities self-test: {len(passed)}/{total}")
    return 0 if not failed else 1


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "self-test":
        return self_test()
    if argv and argv[0] not in ("show", "--json"):
        print(f"usage: bh capabilities [show|--json|self-test]", file=sys.stderr)
        return 2
    print(json.dumps(build(), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
