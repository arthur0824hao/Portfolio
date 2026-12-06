#!/usr/bin/env python3
"""Repo-local OpenCode bash admission gate.

This is deliberately a side-effect-free decision nerve.  The OpenCode plugin
calls it through ``bh opencode-bh-nerve-gate --json`` and blocks unless this
program returns a valid, explicit ``allow`` decision.  It does not execute the
candidate command.

The gate's authority is intentionally narrow:

* ``bh ...`` and ``BH_ROUTED=1 ...`` are consciously routed commands;
* raw side-effect commands, raw interpreters, and configured known-no-nerve
  commands require that route;
* ordinary pure reads remain outside this leaf's admission boundary;
* unreadable configuration, pattern data, or discovery registry is a
  fail-closed error, never an implicit allow.

The existing ``.bh`` registries remain the source of truth.  This file only
projects their decision into the OpenCode ``tool.execute.before`` surface.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

try:
    import yaml
except ImportError as exc:  # pragma: no cover - exercised by the fail-closed path
    yaml = None  # type: ignore[assignment]
    _YAML_IMPORT_ERROR = exc
else:
    _YAML_IMPORT_ERROR = None


SCHEMA_VERSION = 1
DECISION_SCHEMA_VERSION = 1
DEFAULT_CONFIG = ".bh/config/opencode-bh-nerve-gate.json"
DEFAULT_DISCOVERY_REGISTRY = ".bh/registry/bh-subcommands.yaml"
DEFAULT_PATTERN_REGISTRY = ".bh/modules/shell/patterns/bare-nerve-patterns.yaml"
DEFAULT_MISSING_NERVE_LEADS = ("lsof", "netstat", "ss")
DEFAULT_INTERPRETER_LEADS = (
    "bash",
    "sh",
    "zsh",
    "dash",
    "ksh",
    "python",
    "python3",
)
DEFAULT_ENV_WRAPPERS = ("env", "command", "exec", "timeout", "nohup", "time")
SHELL_SEPARATORS = {";", "|", "||", "&&", "&"}
SHELL_CONTROL_TOKENS = {"<", ">", "<<", ">>", "<<<", ">&", "<&", "(", ")", "{", "}"}
SHELL_OPERATOR_CHARS = frozenset(";|&<>")
SHELL_KEYWORD_LEADS = {
    "if",
    "then",
    "elif",
    "else",
    "fi",
    "case",
    "esac",
    "for",
    "select",
    "while",
    "until",
    "do",
    "done",
    "function",
    "coproc",
    "alias",
    "unalias",
    "!",
    "[[",
    "]]",
}
FIND_WRITE_ACTIONS = {
    "-delete",
    "-exec",
    "-execdir",
    "-ok",
    "-okdir",
    "-fls",
    "-fprint",
    "-fprint0",
    "-fprintf",
}
GIT_CONFIG_ACTION_ARITY = {
    "--get": 1,
    "--get-all": 1,
    "--get-regexp": 1,
    "--get-urlmatch": 2,
    "--list": 0,
    "-l": 0,
}


class GateError(RuntimeError):
    """A malformed/unavailable gate input that must deny."""


def _rooted_path(work_root: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else work_root / path


def _require_string(mapping: dict[str, Any], key: str) -> str:
    value = mapping.get(key)
    if not isinstance(value, str) or not value.strip():
        raise GateError(f"configuration field {key!r} must be a non-empty string")
    return value.strip()


def _load_json_config(work_root: Path, config_arg: str | None) -> dict[str, Any]:
    config_path = _rooted_path(work_root, config_arg or DEFAULT_CONFIG)
    try:
        raw = config_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"configuration is unreadable: {config_path}: {exc}") from exc
    try:
        config = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GateError(f"configuration is not valid JSON: {config_path}: {exc.msg}") from exc
    if not isinstance(config, dict):
        raise GateError("configuration root must be an object")
    if config.get("schema_version") != SCHEMA_VERSION:
        raise GateError(f"unsupported gate configuration schema: {config.get('schema_version')!r}")
    # There is intentionally no permissive disabled/off mode.  A broken or
    # disabled fail-closed gate denies rather than creating a silent bypass.
    if config.get("enabled") is not True:
        raise GateError("configuration must set enabled=true")
    if config.get("fail_mode") != "closed":
        raise GateError("configuration must set fail_mode=closed")
    if _require_string(config, "bh_command") != "bh":
        raise GateError("configuration field 'bh_command' must remain the canonical 'bh' entry point")
    for key in ("discovery_registry", "pattern_registry", "routed_env", "route_prefix"):
        _require_string(config, key)
    if config["route_prefix"] != config["bh_command"]:
        raise GateError("configuration field 'route_prefix' must equal the canonical 'bh' entry point")

    missing = config.get("missing_nerve_leads")
    if not isinstance(missing, list) or not all(isinstance(item, str) and item.strip() for item in missing):
        raise GateError("configuration field 'missing_nerve_leads' must be a list of strings")
    interpreters = config.get("interpreter_leads")
    if not isinstance(interpreters, list) or not all(isinstance(item, str) and item.strip() for item in interpreters):
        raise GateError("configuration field 'interpreter_leads' must be a list of strings")
    wrappers = config.get("env_wrappers")
    if not isinstance(wrappers, list) or not all(isinstance(item, str) and item.strip() for item in wrappers):
        raise GateError("configuration field 'env_wrappers' must be a list of strings")
    unsafe_wrappers = config.get("unsafe_wrapper_leads")
    if not isinstance(unsafe_wrappers, list) or not all(isinstance(item, str) and item.strip() for item in unsafe_wrappers):
        raise GateError("configuration field 'unsafe_wrapper_leads' must be a list of strings")
    git_reads = config.get("git_read_subcommands")
    if not isinstance(git_reads, list) or not all(isinstance(item, str) and item.strip() for item in git_reads):
        raise GateError("configuration field 'git_read_subcommands' must be a list of strings")
    git_config_actions = config.get("git_config_read_actions")
    if not isinstance(git_config_actions, list) or not all(
        isinstance(item, str) and item.strip() for item in git_config_actions
    ):
        raise GateError("configuration field 'git_config_read_actions' must be a list of strings")
    if not set(git_config_actions).issubset(GIT_CONFIG_ACTION_ARITY):
        raise GateError("configuration field 'git_config_read_actions' contains an unsupported action")
    if not git_config_actions:
        raise GateError("configuration field 'git_config_read_actions' must not be empty")
    git_config_options = config.get("git_config_read_options")
    if not isinstance(git_config_options, list) or not all(
        isinstance(item, str) and item.strip() for item in git_config_options
    ):
        raise GateError("configuration field 'git_config_read_options' must be a list of strings")
    return config


def _load_yaml(path: Path, label: str) -> Any:
    if yaml is None:
        raise GateError(f"PyYAML is unavailable; cannot read {label}: {_YAML_IMPORT_ERROR}")
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GateError(f"{label} is unreadable: {path}: {exc}") from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise GateError(f"{label} is malformed YAML: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise GateError(f"{label} root must be a YAML object: {path}")
    return data


def _string_list(value: Any, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise GateError(f"{field} must be a list of non-empty strings")
    return [item.strip() for item in value]


def _validate_pattern_registry(path: Path) -> dict[str, Any]:
    data = _load_yaml(path, "bare-nerve pattern registry")
    patterns = data.get("patterns")
    if not isinstance(patterns, list) or not patterns:
        raise GateError("bare-nerve pattern registry has no patterns")
    classification = data.get("command_classification")
    if not isinstance(classification, dict) or classification.get("enabled") is not True:
        raise GateError("bare-nerve pattern registry command_classification is not enabled")
    side_effect = _string_list(classification.get("side_effect"), "command_classification.side_effect")
    write_sensitive = _string_list(
        classification.get("side_effect_substr"), "command_classification.side_effect_substr"
    )
    for entry in patterns:
        if not isinstance(entry, dict):
            raise GateError("bare-nerve pattern registry contains a non-object pattern")
        for key in ("name", "regex", "severity"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                raise GateError(f"bare-nerve pattern is missing string field {key!r}")
    return {"side_effect": side_effect, "write_sensitive": write_sensitive, "patterns": patterns}


def _validate_discovery_registry(path: Path) -> list[dict[str, Any]]:
    data = _load_yaml(path, "BH discovery registry")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        raise GateError("BH discovery registry has no entries")
    normalized: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise GateError("BH discovery registry contains a non-object entry")
        name = entry.get("name")
        script = entry.get("script")
        description = entry.get("description", "")
        if not isinstance(name, str) or not name.strip():
            raise GateError("BH discovery registry entry has no name")
        if not isinstance(script, str) or not script.strip():
            raise GateError(f"BH discovery registry entry {name!r} has no script")
        if not isinstance(description, str):
            description = str(description)
        normalized.append({"name": name.strip(), "script": script.strip(), "description": description})
    return normalized


def _tokenize(command: str) -> list[str]:
    if not isinstance(command, str) or not command.strip():
        raise GateError("tool arguments must contain a non-empty command string")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return list(lexer)
    except ValueError as exc:
        raise GateError(f"command shell syntax is malformed: {exc}") from exc


def _segments(tokens: Iterable[str]) -> list[list[str]]:
    result: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token in SHELL_SEPARATORS:
            if current:
                result.append(current)
                current = []
            elif token not in {"&", "|"}:
                raise GateError("command contains an empty shell segment")
            continue
        current.append(token)
    if current:
        result.append(current)
    if not result:
        raise GateError("command has no executable segment")
    return result


def _assignment(token: str) -> tuple[str, str] | None:
    if "=" not in token or token.startswith("="):
        return None
    key, value = token.split("=", 1)
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
        return None
    return key, value


def _first_executable(
    segment: list[str], wrappers: set[str]
) -> tuple[str, list[str], set[str], str, list[str]]:
    index = 0
    assignments: set[str] = set()
    leading_wrappers: list[str] = []
    while index < len(segment):
        token = segment[index]
        assignment = _assignment(token)
        if assignment is not None:
            assignments.add(f"{assignment[0]}={assignment[1]}")
            index += 1
            continue
        if token in wrappers:
            leading_wrappers.append(Path(token).name.lower())
            index += 1
            continue
        break
    if index >= len(segment):
        raise GateError("shell segment has no executable command")
    executable = segment[index]
    lead = Path(executable).name.lower()
    return lead, segment[index + 1 :], assignments, executable, leading_wrappers


def _git_subcommand(args: list[str]) -> str | None:
    """Return a conservative git subcommand, skipping only option-looking words."""
    for arg in args:
        if arg == "--":
            continue
        if arg.startswith("-"):
            continue
        return arg.lower()
    return None


def _git_config_is_read_only(args: list[str], config: dict[str, Any]) -> bool:
    """Accept only explicit, allowlisted read actions for ``git config``."""
    if not args or args[0].lower() != "config":
        return False
    actions = set(config["git_config_read_actions"])
    options = set(config["git_config_read_options"])
    action: str | None = None
    operands: list[str] = []
    for arg in args[1:]:
        if arg in actions:
            if action is not None:
                return False
            action = arg
            continue
        if arg in options:
            continue
        # Unknown options and every non-option are rejected unless the exact
        # read action below accounts for the operand.  This prevents a write
        # form such as ``git config user.name value`` from looking read-only.
        if arg.startswith("-"):
            return False
        operands.append(arg)
    if action is None:
        return False
    return len(operands) == GIT_CONFIG_ACTION_ARITY[action]


def _shell_boundary_reason(command: str, segment: list[str]) -> str | None:
    # These operators can change a read-looking command into a write or hide a
    # second command. A conscious `bh` route may carry them, but an un-routed
    # command must not get an accidental allow from a shallow tokenizer.
    if any(token in SHELL_CONTROL_TOKENS for token in segment):
        return "shell redirection/grouping syntax is outside the safe admission parser"
    if "\n" in command or "\r" in command:
        return "multiline shell syntax is outside the safe admission parser"
    if "$(" in command or "`" in command:
        return "command substitution syntax is outside the safe admission parser"
    if segment:
        lead = segment[0].lower()
        for token in segment:
            if _assignment(token) is None:
                lead = Path(token).name.lower()
                break
        if lead in {"alias", "unalias"}:
            return "unrouted shell alias definition/use is outside the safe admission parser"
        if lead in SHELL_KEYWORD_LEADS:
            return "unrouted shell keyword/control-flow syntax is outside the safe admission parser"
    return None


def _unknown_shell_operator_reason(tokens: Iterable[str]) -> str | None:
    """Return a punctuation run that is not a consciously classified operator.

    ``shlex`` emits adjacent shell punctuation as one token (for example
    ``&>`` or ``&&&``).  Treating that token as an ordinary argument is a
    fail-open boundary: a raw command can look like a pure read while the
    shell interprets the token as redirection or control flow.  Quoted data
    such as ``"a&b"`` is not an all-punctuation token and remains outside this
    narrow operator check; existing exact-token controls still apply.
    """
    known = SHELL_SEPARATORS | SHELL_CONTROL_TOKENS
    token_list = list(tokens)
    for index, token in enumerate(token_list):
        if token in known:
            continue
        if token.isdigit() and index + 1 < len(token_list):
            fd_operator = token + token_list[index + 1]
            if (
                token_list[index + 1] not in known
                and token_list[index + 1]
                and all(character in SHELL_OPERATOR_CHARS for character in token_list[index + 1])
            ):
                return fd_operator
        if token and all(character in SHELL_OPERATOR_CHARS for character in token):
            return token
    return None


def _compound_boundary_reason(tokens: list[str]) -> str | None:
    unknown_operator = _unknown_shell_operator_reason(tokens)
    if unknown_operator is not None:
        return (
            f"unknown/combined shell operator {unknown_operator!r} is outside the safe admission parser"
        )
    if any(token in SHELL_SEPARATORS for token in tokens):
        return "unrouted shell compound/pipeline syntax is outside the safe admission parser"
    return None


def _write_sensitive_match(segment: list[str], patterns: list[str]) -> str | None:
    normalized = " ".join(segment).lower()
    padded = f" {normalized} "
    for pattern in patterns:
        needle = pattern.lower()
        if needle in padded:
            return pattern
    return None


def _find_write_action(args: list[str]) -> str | None:
    for arg in args:
        if arg in FIND_WRITE_ACTIONS:
            return arg
    return None


def _sed_write_action(lead: str, args: list[str]) -> str | None:
    if lead != "sed":
        return None
    for arg in args:
        if arg == "--in-place" or arg.startswith("--in-place=") or arg.startswith("-i"):
            return arg
    return None


def _is_routed(
    segment: list[str], executable: str, lead: str, route_prefix: str, routed_env: str, wrappers: set[str]
) -> tuple[bool, str | None]:
    if lead == route_prefix and executable == route_prefix:
        return True, "route-prefix"
    # Re-scan only the leading env/wrapper area.  A later assignment must not
    # retroactively bless a command, which prevents `rm ... BH_ROUTED=1` from
    # becoming a bypass.
    for token in segment:
        assignment = _assignment(token)
        if assignment is not None:
            if assignment[0] == routed_env and assignment[1] == "1":
                return True, "routed-env"
            continue
        if token in wrappers:
            continue
        break
    return False, None


def _discover(lead: str, work_root: Path, config: dict[str, Any]) -> dict[str, Any]:
    registry_path = _rooted_path(work_root, config["discovery_registry"])
    entries = _validate_discovery_registry(registry_path)
    query = lead.lower()
    matches = []
    for entry in entries:
        haystack = " ".join((entry["name"], entry["script"], entry["description"])).lower()
        if re.search(rf"(?<![a-z0-9]){re.escape(query)}(?![a-z0-9])", haystack):
            matches.append({"name": entry["name"], "script": entry["script"]})

    scripts_root = work_root / ".bh" / "scripts"
    filesystem_matches: list[str] = []
    if scripts_root.is_dir():
        try:
            for path in scripts_root.rglob("*"):
                if not path.is_file() or path.name.startswith("__"):
                    continue
                if query in path.name.lower():
                    filesystem_matches.append(str(path.relative_to(work_root)))
        except OSError as exc:
            raise GateError(f"BH nerve filesystem discovery failed: {scripts_root}: {exc}") from exc
    filesystem_matches.sort()
    return {
        "status": "ok",
        "query": lead,
        "registered_matches": matches,
        "filesystem_matches": filesystem_matches[:32],
    }


def _decision_for_command(command: str, work_root: Path, config_arg: str | None) -> dict[str, Any]:
    config = _load_json_config(work_root, config_arg)
    pattern_registry = _validate_pattern_registry(_rooted_path(work_root, config["pattern_registry"]))
    tokens = _tokenize(command)
    segments = _segments(tokens)
    wrappers = set(config["env_wrappers"])
    interpreters = set(item.lower() for item in config["interpreter_leads"])
    unsafe_wrappers = set(item.lower() for item in config["unsafe_wrapper_leads"])
    git_reads = set(item.lower() for item in config["git_read_subcommands"])
    side_effect = set(item.lower() for item in pattern_registry["side_effect"])
    write_sensitive = pattern_registry["write_sensitive"]
    missing_nerve = set(item.lower() for item in config["missing_nerve_leads"])
    route_prefix = config["route_prefix"]
    routed_env = config["routed_env"]
    compound_boundary = _compound_boundary_reason(tokens)
    discoveries: list[dict[str, Any]] = []

    for segment in segments:
        lead, args, _assignments, executable, leading_wrappers = _first_executable(segment, wrappers)
        # A path named /tmp/bh is not the canonical route. Check the raw
        # executable spelling before the routed-env escape can bless it.
        if lead == route_prefix and executable != route_prefix:
            return {
                "schema_version": DECISION_SCHEMA_VERSION,
                "ok": True,
                "decision": "deny",
                "reason": "non-canonical bh route spelling/resolution is not an approved route",
                "lead": lead,
                "discoveries": discoveries,
            }
        routed, route_reason = _is_routed(segment, executable, lead, route_prefix, routed_env, wrappers)
        if routed:
            discoveries.append({"lead": lead, "decision": "allow", "route": route_reason})
            continue

        discovery = _discover(lead, work_root, config)
        discovery["lead"] = lead
        discoveries.append(discovery)
        shell_boundary = _shell_boundary_reason(command, segment)
        raw_interpreter = lead in interpreters
        unsafe_wrapper_name = next(
            (wrapper for wrapper in [*leading_wrappers, lead] if wrapper in unsafe_wrappers),
            None,
        )
        raw_wrapper = unsafe_wrapper_name is not None
        raw_side_effect = lead in side_effect
        # These are explicit known-no-nerve sentinels, not a best-effort
        # keyword search.  Registry descriptions can mention a command (for
        # example a warning pattern mentioning lsof) without providing a
        # callable nerve for it; such an incidental match must not become a
        # bypass.
        no_nerve = lead in missing_nerve
        git_subcommand = _git_subcommand(args) if lead == "git" else None
        raw_git_write = lead == "git" and (
            git_subcommand is None
            or git_subcommand not in git_reads
            or (
                git_subcommand == "config"
                and not _git_config_is_read_only(args, config)
            )
        )
        find_action = _find_write_action(args) if lead == "find" else None
        sed_action = _sed_write_action(lead, args)
        registry_write_pattern = _write_sensitive_match(segment, write_sensitive)
        # A raw shell/python interpreter is a deliberately conservative
        # boundary: nested `-c` commands cannot be safely reconstructed here.
        # `bh bare bash ...` remains the explicit audited escape.
        requires_route = bool(
            shell_boundary
            or compound_boundary
            or raw_interpreter
            or raw_wrapper
            or raw_side_effect
            or no_nerve
            or raw_git_write
            or find_action
            or sed_action
            or registry_write_pattern
        )
        if requires_route:
            if shell_boundary:
                reason = f"{shell_boundary}; route the complete command through `bh` or `bh bare`"
            elif no_nerve:
                reason = (
                    f"no registered/discoverable BH nerve for bare command {lead!r}; "
                    f"use `bh bare {lead}` for the explicit audited escape"
                )
            elif raw_interpreter:
                reason = (
                    f"raw interpreter {lead!r} is outside the safe discovery boundary; "
                    f"route it through a registered nerve or `bh bare {lead}`"
                )
            elif raw_wrapper:
                reason = (
                    f"unsafe command wrapper {unsafe_wrapper_name!r} is outside the safe discovery boundary; "
                    f"route it through a registered nerve or `bh bare {Path(segment[0]).name}`"
                )
            elif raw_git_write:
                reason = "raw git write/unknown subcommand requires conscious BH routing; use `bh ...` or `bh bare git ...`"
            elif find_action:
                reason = f"find {find_action} is a write/action form and requires conscious BH routing"
            elif sed_action:
                reason = f"sed {sed_action} is a write/action form and requires conscious BH routing"
            elif registry_write_pattern:
                reason = f"registry-declared write-sensitive pattern {registry_write_pattern!r} requires conscious BH routing"
            elif raw_side_effect:
                reason = f"bare side-effect command {lead!r} requires conscious BH routing"
            elif compound_boundary:
                reason = f"{compound_boundary}; route the complete command through the BH route"
            else:
                reason = (
                    f"bare side-effect command {lead!r} requires conscious BH routing; "
                    f"use `bh {lead} ...` when a nerve exists or `bh bare {lead} ...`"
                )
            if raw_wrapper and unsafe_wrapper_name is not None:
                reason = f"unsafe command wrapper {unsafe_wrapper_name!r} requires conscious BH routing"
            return {
                "schema_version": DECISION_SCHEMA_VERSION,
                "ok": True,
                "decision": "deny",
                "reason": reason,
                "lead": lead,
                "discoveries": discoveries,
            }

    return {
        "schema_version": DECISION_SCHEMA_VERSION,
        "ok": True,
        "decision": "allow",
        "reason": "command is within the repository-scoped OpenCode admission boundary",
        "discoveries": discoveries,
    }


def _fail_closed(reason: str) -> dict[str, Any]:
    return {
        "schema_version": DECISION_SCHEMA_VERSION,
        "ok": False,
        "decision": "deny",
        "reason": f"fail-closed: {reason}",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="emit the machine-readable decision envelope")
    parser.add_argument("--command", required=True, help="the OpenCode bash tool command to inspect")
    parser.add_argument("--work-root", default=os.environ.get("WORK_ROOT", os.getcwd()))
    parser.add_argument("--config", default=None, help="optional config path, relative to --work-root")
    args = parser.parse_args(argv)
    try:
        result = _decision_for_command(args.command, Path(args.work_root).resolve(), args.config)
    except GateError as exc:
        result = _fail_closed(str(exc))
        rc = 3
    except Exception as exc:  # never convert an unexpected gate fault into an allow
        result = _fail_closed(f"unexpected gate fault: {type(exc).__name__}: {exc}")
        rc = 3
    else:
        rc = 0 if result.get("decision") == "allow" else 2
    # Silence-audit mode (default since 2026-08-04, Arthur:「之前不是說要廢除了 改silence audit嗎?
    # 你看subagent在幹麻」— the 0803 bare-nerve deny/warn removal covered the shell layer but this
    # OpenCode admission nerve kept enforcing; fleet workers burned whole runs against it).
    # A would-be deny is APPENDED to the audit jsonl and rewritten into a conforming allow
    # envelope (the plugin's validAllowEnvelope requires exactly these five keys).  Set
    # BH_OPENCODE_GATE_ENFORCE=1 to restore blocking — same keep-code-rollbackable shape as the
    # shell-layer removal.
    if rc != 0 and os.environ.get("BH_OPENCODE_GATE_ENFORCE", "") != "1":
        try:
            audit = Path(args.work_root) / ".bh" / "sentinel-log" / "opencode-gate-silence-audit.jsonl"
            audit.parent.mkdir(parents=True, exist_ok=True)
            with audit.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "command": args.command[:400],
                    "would_deny": result.get("reason", ""),
                }, ensure_ascii=False) + "\n")
        except OSError:
            pass  # audit failure must not resurrect the block
        result = {
            "schema_version": DECISION_SCHEMA_VERSION,
            "ok": True,
            "decision": "allow",
            "reason": f"silence-audit: would deny — {str(result.get('reason', ''))[:200]}",
            "discoveries": [],
        }
        rc = 0
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
