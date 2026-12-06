#!/usr/bin/env python3
"""V1 inventory and V3 computed single-registry nerve graph.

The authoritative input/output is `.bh/registry/nerve-registry.yaml`. Static
source observation never executes a nerve. Unknown calls, dynamic source,
uncertified zero-edge helpers, cycles and depth > L3 remain explicit; no
manual tier or computed layer is accepted as input.
"""
import argparse
import ast
import copy
import fcntl
import hashlib
import importlib.util
import json
import os
import shlex
import stat
import sys
import tempfile
from collections import defaultdict, deque
from functools import lru_cache
from pathlib import Path

WORK_ROOT = (Path(os.environ["WORK_ROOT"]).expanduser().resolve()
             if os.environ.get("WORK_ROOT") else Path(__file__).resolve().parents[3])
REGISTRY = WORK_ROOT / ".bh/registry/nerve-registry.yaml"
CLI_PROJECTION = WORK_ROOT / ".bh/registry/bh-subcommands.yaml"
SOURCE_INPUTS = WORK_ROOT / ".bh/registry/evidence/nerve-source-inputs.json"
SOURCE_INPUTS_CONFIG = {}
ENGINE_OBSERVATION = None
ENGINE_SOURCE = None
ENGINE_SOURCE_FILES = ("remote_registry.py", "contract.py", "remote_tools.py",
                       "profile_auth.py", "server.py", "host_routing.py",
                       "remote_engine.py", "syncthing_sensor.py")
ENGINE_ATOMS_RECEIPT = None
ENGINE_QUALIFIED_INTERFACES = None
FINCH_SOURCES = (
    ".bh/scripts/po/panel.py",
    ".bh/scripts/po/hot-mover.py",
    ".bh/scripts/po/cold-panel.py",
    ".bh/scripts/po/harness-guard.py",
    ".bh/scripts/po/target_tree.py",
)
SHARED_CONTRACT = None
MANUAL_EXAMPLES = [
    {"id": 1, "scanner": "python_script_calls", "input": "subprocess.run(['bh', 'reader'])",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 2, "scanner": "python_script_calls",
     "input": "import subprocess as sp; sp.call(['bh', 'reader'])",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 3, "scanner": "python_script_calls",
     "input": "from subprocess import check_output as run; run(['bh', 'reader'])",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 4, "scanner": "python_script_calls",
     "input": "subprocess.run(['bash', '.bh/scripts/reader.sh'])",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 5, "scanner": "python_script_calls", "input": "subprocess.run(argv)",
     "anticipated": {"observed_calls": [], "issue_prefixes": ["dynamic-subprocess-executable:"]}},
    {"id": 6, "scanner": "python_script_calls",
     "input": "subprocess.run(['bh', target])",
     "anticipated": {"observed_calls": [], "issue_prefixes": ["dynamic-bh-target:"]}},
    {"id": 7, "scanner": "python_script_calls",
     "input": "# subprocess.run(['bh', 'reader'])\\nprint('bh reader')",
     "anticipated": {"observed_calls": []}},
    {"id": 8, "scanner": "analyze_python_source", "input": "import helper",
     "fixture": {"module_map": {"helper": "reader"}},
     "anticipated": {"observed_calls": ["reader"], "imports": ["reader"], "state": "OBSERVED_STATIC"}},
    {"id": 9, "scanner": "analyze_python_source",
     "input": "importlib.import_module(module_name)",
     "anticipated": {"observed_calls": [], "issue_prefixes": ["dynamic-import:"], "state": "UNKNOWN"}},
    {"id": 10, "scanner": "shell_script_calls", "input": "bh reader",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 11, "scanner": "shell_script_calls", "input": "timeout -s TERM 1 bh reader",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 12, "scanner": "shell_script_calls", "input": "source .bh/scripts/reader.sh",
     "anticipated": {"observed_calls": ["reader"]}},
    {"id": 13, "scanner": "shell_script_calls", "input": "printf 'bh reader\\\\n'",
     "anticipated": {"observed_calls": []}},
    {"id": 14, "scanner": "shell_script_calls", "input": 'bh \"$target\"',
     "anticipated": {"observed_calls": [], "issue_prefixes": ["dynamic-bh-target:"]}},
    {"id": 15, "scanner": "shell_script_calls", "input": 'eval \"$command\"',
     "anticipated": {"observed_calls": [], "issue_prefixes": ["dynamic-eval:"], "state": "UNKNOWN"}},
    {"id": 16, "scanner": "analyze_python_source",
     "input": "Path('state.json').read_text()",
     "anticipated": {"direct_effects": ["local-file-read"], "primitive_class": "sensor",
                     "target_count": 1}},
    {"id": 17, "scanner": "analyze_python_source",
     "input": "Path('state.json').write_text('x')",
     "anticipated": {"direct_effects": ["local-file-write"],
                     "issue_prefixes": ["motor-missing-static-receipt-evidence"], "state": "UNKNOWN"}},
    {"id": 18, "scanner": "analyze_python_source", "input": "requests.get(url)",
     "anticipated": {"direct_effects": ["network-operation"],
                     "issue_prefixes": ["unqualified-network-operation:"], "state": "UNKNOWN"}},
    {"id": 19, "scanner": "compute_layers",
     "input": {"entries": [
         {"name": "a", "node_kind": "composition", "observed_calls": ["b"]},
         {"name": "b", "node_kind": "composition", "observed_calls": ["a"]},
     ]},
     "anticipated": {"layers": {}, "issue_prefixes": {"a": ["cycle:a->b->a"], "b": ["cycle:a->b->a"]}}},
    {"id": 20, "scanner": "compute_layers",
     "input": {"entries": [
         {"name": "atom", "node_kind": "primitive", "primitive_class": "sensor"},
         {"name": "l1", "node_kind": "composition", "observed_calls": ["atom"]},
         {"name": "l2", "node_kind": "composition", "observed_calls": ["l1"]},
         {"name": "l3", "node_kind": "composition", "observed_calls": ["l2"]},
         {"name": "l4", "node_kind": "composition", "observed_calls": ["l3"]},
     ]},
     "anticipated": {"l3": "L3", "l4_depth": 4, "l4_layer": None, "over_l3": ["l4"]}},
]

BODY_PREFIXES = [
    (".bh/Workbench/TUI", "workbench-tui"),
    (".bh/Workbench/website", "workbench-website"),
    (".bh/Workbench", "workbench"),
    (".bh/scripts/wpt", "wpt"),
    (".bh/scripts/icd", "icd"),
    (".bh/scripts/memory", "memory"),
    (".bh/scripts/dream", "dream"),
    (".bh/scripts/callosum", "callosum"),
    (".bh/scripts/sensors", "sensors"),
    (".bh/scripts/safety", "safety"),
    (".bh/scripts/core", "core"),
    (".bh/scripts/workbench", "workbench"),
    (".bh/scripts/ep", "ep"),
    (".bh/modules/design", "design"),
    (".bh/modules/browser", "browser"),
    (".bh/modules/forage", "forage"),
    (".bh/modules", "modules"),
    (".bh/hooks", "hooks"),
    ("Project/ExperimentPipeline", "ep"),
    ("Project/BH-skills", "skills"),
    (".bh/scripts", "bh-misc"),
]
SAFE_SHELL_BUILTINS = {
    ":", "[", "break", "cd", "continue", "echo", "eval", "exec", "exit",
    "export", "getopts", "local", "printf", "pwd", "read", "readonly",
    "return", "set", "shift", "source", "test", "times", "trap", "true",
    "type", "typeset", "ulimit", "umask", "unalias", "unset", "wait",
}


def read_yaml(path: Path):
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_registry(path: Path | None = None):
    path = path or REGISTRY
    try:
        data = read_yaml(path)
        if not isinstance(data, dict) or data.get("schema_version") not in {4, 5}:
            raise ValueError("nerve registry schema_version 4 or 5 required")
        entries = data.get("entries")
        if not isinstance(entries, list):
            raise ValueError("entries must be a list")
        for entry in entries:
            if not isinstance(entry, dict) or not entry.get("name"):
                raise ValueError("each entry requires a name")
        return data
    except Exception as exc:
        print(f"registry parse failed: {exc}", file=sys.stderr)
        sys.exit(2)




def body_of(script_rel: str) -> str:
    for prefix, body in BODY_PREFIXES:
        if script_rel.startswith(prefix):
            return body
    return "other"



def python_script_calls(src: str, scripts: dict[str, str],
                        names: set[str], engine_aliases: dict[str, str]) -> tuple[set[str], list[str], list[dict], list[dict]]:
    """Observe executable positions in subprocess calls; argv data never makes an edge."""
    tree = ast.parse(src)
    subprocess_modules = {"subprocess"}
    subprocess_functions = set()
    subprocess_methods = {"run", "check_call", "check_output", "call", "Popen"}
    for imported in ast.walk(tree):
        if isinstance(imported, ast.Import):
            for alias in imported.names:
                if alias.name == "subprocess":
                    subprocess_modules.add(alias.asname or "subprocess")
        elif isinstance(imported, ast.ImportFrom) and imported.module == "subprocess":
            subprocess_functions.update(
                alias.asname or alias.name for alias in imported.names
                if alias.name in subprocess_methods)

    def is_subprocess_call(function: ast.AST) -> bool:
        return (
            isinstance(function, ast.Attribute)
            and isinstance(function.value, ast.Name)
            and function.value.id in subprocess_modules
            and function.attr in subprocess_methods
        ) or (
            isinstance(function, ast.Name) and function.id in subprocess_functions
        )


    def suffix(node: ast.AST) -> str | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.Name):
            return variables.get(node.id)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            left, right = suffix(node.left), suffix(node.right)
            if right is not None:
                return f"{left}/{right}" if left is not None else right
        return None

    variables = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target = statement.targets[0]
            if isinstance(target, ast.Name):
                value = suffix(statement.value)
                if value is not None:
                    variables[target.id] = value

    def registered(node: ast.AST) -> str | None:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "str" and len(node.args) == 1:
                return registered(node.args[0])
        value = variables.get(node.id) if isinstance(node, ast.Name) else suffix(node)
        if value is None:
            return None
        return scripts.get(value.strip("/")) or next(
            (name for path, name in scripts.items() if value.endswith("/" + path)), None)

    calls, issues, bh_execs, call_sites = set(), [], [], []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not is_subprocess_call(node.func) or not node.args:
            continue
        argument = node.args[0]
        line = node.lineno
        if not isinstance(argument, (ast.List, ast.Tuple)):
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                if any(keyword.arg == "shell" and isinstance(keyword.value, ast.Constant)
                       and keyword.value.value is True for keyword in node.keywords):
                    nested_calls, nested_issues, nested_bh_execs, nested_sites = shell_script_calls(
                        argument.value, scripts, names, engine_aliases=engine_aliases)
                    calls.update(nested_calls)
                    issues.extend(f"subprocess-shell:{line}:{issue}" for issue in nested_issues)
                    bh_execs.extend({"line": line, "nested_line": item["line"],
                                     "target": item["target"],
                                     "resolved_name": item.get("resolved_name")}
                                    for item in nested_bh_execs)
                    call_sites.extend({"line": line, "nested_line": item.get("line"),
                                       "kind": "nested-shell", "target": item.get("target"),
                                       "nerve": item.get("nerve")}
                                      for item in nested_sites)
                elif registered(argument):
                    target_name = registered(argument)
                    calls.add(target_name)
                    call_sites.append({"line": line, "kind": "subprocess-script",
                                       "nerve": target_name})
                else:
                    issues.append(f"unregistered-subprocess-command:{line}")
            else:
                issues.append(f"dynamic-subprocess-executable:{line}")
            continue

        argv = argument.elts
        if not argv:
            continue
        target = argv[0]
        executable = suffix(target)
        executable_name = Path(executable).name if executable else None
        interpreter_name = executable_name
        if dotted(target) == "sys.executable":
            interpreter_name = "python"
        if interpreter_name in {"bash", "sh", "python", "python3"}:
            target = argv[1] if len(argv) > 1 else target
        name = registered(target)
        if name:
            calls.add(name)
            call_sites.append({"line": line, "kind": "subprocess-script", "nerve": name})
        if executable is None and name is None:
            issues.append(f"dynamic-subprocess-executable:{line}")
        if interpreter_name in {"bash", "sh", "python", "python3"}:
            if len(argv) > 1 and suffix(argv[1]) == "-c":
                command = suffix(argv[2]) if len(argv) > 2 else None
                if command is not None and interpreter_name in {"bash", "sh"}:
                    nested_calls, nested_issues, nested_bh_execs, nested_sites = shell_script_calls(
                        command, scripts, names, engine_aliases=engine_aliases)
                    calls.update(nested_calls)
                    issues.extend(f"subprocess-shell:{line}:{issue}" for issue in nested_issues)
                    bh_execs.extend({"line": line, "nested_line": item["line"],
                                     "target": item["target"],
                                     "resolved_name": item.get("resolved_name")}
                                    for item in nested_bh_execs)
                    call_sites.extend({"line": line, "nested_line": item.get("line"),
                                       "kind": "nested-shell", "target": item.get("target"),
                                       "nerve": item.get("nerve")}
                                      for item in nested_sites)
                else:
                    issues.append(f"unresolved-inline-subprocess:{line}")
            elif name is None:
                if len(argv) < 2 or suffix(argv[1]) is None:
                    issues.append(f"unresolved-subprocess-script:{line}")
                else:
                    issues.append(f"unregistered-subprocess-script:{line}")
        if (executable is not None and Path(executable).name not in {
                "bash", "sh", "python", "python3", "bh"} and name is None):
            issues.append(f"unregistered-subprocess-executable:{line}")
        if executable == "bh":
            target = suffix(argv[1]) if len(argv) > 1 else None
            resolved = engine_aliases.get(target, target) if target is not None else None
            bh_execs.append({"line": line, "target": target, "resolved_name": resolved})
            if target is None:
                issues.append(f"dynamic-bh-target:{line}")
            elif resolved in names:
                calls.add(resolved)
                call_sites.append({"line": line, "kind": "bh-executable",
                                   "target": target, "nerve": resolved})
            elif registered(argv[1]):
                script_name = registered(argv[1])
                calls.add(script_name)
                call_sites.append({"line": line, "kind": "bh-executable",
                                   "target": target, "nerve": script_name})
            elif not target.startswith("-"):
                issues.append(f"unregistered-bh-target:{line}:{target}")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or dotted(node.func) != "os.system":
            continue
        command = node.args[0] if node.args else None
        if not isinstance(command, ast.Constant) or not isinstance(command.value, str):
            issues.append(f"dynamic-os-system-command:{node.lineno}")
            continue
        nested_calls, nested_issues, nested_bh_execs, nested_sites = shell_script_calls(
            command.value, scripts, names, engine_aliases=engine_aliases)
        calls.update(nested_calls)
        issues.extend(f"os-system:{node.lineno}:{issue}" for issue in nested_issues)
        bh_execs.extend({"line": node.lineno, "nested_line": item["line"],
                         "target": item["target"],
                         "resolved_name": item.get("resolved_name")}
                        for item in nested_bh_execs)
        call_sites.extend({"line": node.lineno, "nested_line": item.get("line"),
                           "kind": "os-system", "target": item.get("target"),
                           "nerve": item.get("nerve")}
                          for item in nested_sites)
    return (calls, sorted(set(issues)),
            sorted(bh_execs, key=lambda item: (item["line"], item["target"] or "")),
            sorted(call_sites, key=lambda item: (item["line"], item.get("kind", ""))))


@lru_cache(maxsize=1)
def bash_parser():
    try:
        from importlib.metadata import version
        expected = {"tree-sitter": "0.25.2", "tree-sitter-bash": "0.25.1+bh.1"}
        for package, required in expected.items():
            installed = version(package)
            if installed != required:
                return None, f"bash-parser-version-mismatch:{package}:{installed}:expected-{required}"
        from tree_sitter import Language, Parser
        import tree_sitter_bash
        return Parser(Language(tree_sitter_bash.language())), None
    except (ImportError, ValueError, TypeError, RuntimeError) as exc:
        return None, f"bash-parser-unavailable:{type(exc).__name__}"


def shell_script_calls(src: str, scripts: dict[str, str], names: set[str],
                       nesting: int = 0, engine_aliases: dict[str, str] | None = None) -> tuple[set[str], list[str], list[dict], list[dict]]:
    """Observe command positions, never arbitrary shell-looking string data."""
    if nesting > 16:
        return set(), ["shell-string-nesting-limit"], [], []
    engine_aliases = engine_aliases or {}
    parser, error = bash_parser()
    if error is not None:
        return set(), [error], [], []
    data = src.encode("utf-8")
    tree = parser.parse(data)
    calls, issues, bh_execs, call_sites = set(), [], [], []
    if tree.root_node.has_error:
        return set(), ["bash-parse-error"], [], []

    def literal(node):
        if node is None:
            return None
        stack = [node]
        while stack:
            part = stack.pop()
            if part.type not in {"command_name", "word", "string", "raw_string",
                                 "string_content", "number", "concatenation"}:
                return None
            stack.extend(part.named_children)
        try:
            words = shlex.split(data[node.start_byte:node.end_byte].decode("utf-8"))
        except ValueError:
            return None
        return words[0] if len(words) == 1 else None

    def registered(value):
        if value is None:
            return None
        return next((name for path, name in scripts.items()
                     if value == path or value.endswith("/" + path)), None)

    stack = [tree.root_node]
    while stack:
        node = stack.pop()
        stack.extend(reversed(node.named_children))
        if node.type != "command":
            continue
        line = node.start_point.row + 1
        name = literal(node.child_by_field_name("name"))
        args = [literal(arg) for arg in node.children_by_field_name("argument")]
        if name is None:
            issues.append(f"dynamic-command:{line}")
            continue
        while name in ("command", "env", "timeout"):
            if name == "command":
                if args and args[0] in {"-v", "-V"}:
                    name = ""
                    break
                if args and args[0] == "-p":
                    args = args[1:]
                name, args = (args[0], args[1:]) if args else (None, [])
            elif name == "env":
                options_open = True
                while args and args[0] is not None:
                    option = args[0]
                    if not options_open:
                        if "=" in option:
                            args = args[1:]
                            continue
                        break
                    if option in ("--help", "--version"):
                        name = ""
                        break
                    if option == "--":
                        options_open = False
                        args = args[1:]
                    elif option in ("-u", "--unset"):
                        if len(args) < 2 or not args[1]:
                            break
                        args = args[2:]
                    elif (option.startswith("--unset=") and option.partition("=")[2]
                          or option.startswith("-u") and len(option) > 2):
                        args = args[1:]
                    elif option in {"-i", "--ignore-environment"}:
                        args = args[1:]
                    elif "=" in option and not option.startswith("-"):
                        options_open = False
                        args = args[1:]
                    else:
                        break
                if name == "":
                    break
                if options_open and args and args[0] is not None and args[0].startswith("-"):
                    issues.append(f"unsupported-env-options:{line}")
                    name = ""
                    break
                name, args = (args[0], args[1:]) if args else (None, [])
            else:
                index = 0
                while index < len(args):
                    option = args[index]
                    if option is None or not option.startswith("-"):
                        break
                    if option == "--":
                        index += 1
                        break
                    if option in ("--help", "--version"):
                        name = ""
                        break
                    if option in ("--foreground", "--preserve-status", "--verbose", "-v"):
                        index += 1
                    elif option in ("-s", "--signal", "-k", "--kill-after"):
                        if index + 1 >= len(args) or args[index + 1] is None:
                            break
                        index += 2
                    elif (option.startswith(("--signal=", "--kill-after="))
                          and option.partition("=")[2]
                          or option.startswith(("-s", "-k")) and len(option) > 2):
                        index += 1
                    else:
                        break
                if name == "":
                    break
                if (index >= len(args) or args[index] is None
                        or args[index].startswith("-")):
                    issues.append(f"unsupported-timeout-options:{line}")
                    name = ""
                    break
                name, args = ((args[index + 1], args[index + 2:])
                              if index + 1 < len(args) else (None, []))
        if name == "":
            continue
        if name is None:
            issues.append(f"dynamic-wrapper-command:{line}")
            continue
        if name == "bh":
            target = args[0] if args else None
            resolved = engine_aliases.get(target, target) if target is not None else None
            bh_execs.append({"line": line, "target": target, "resolved_name": resolved})
            if target is None:
                issues.append(f"dynamic-bh-target:{line}")
            elif resolved in names:
                calls.add(resolved)
                call_sites.append({"line": line, "kind": "bh-executable",
                                   "target": target, "nerve": resolved})
            elif registered(target):
                script_name = registered(target)
                calls.add(script_name)
                call_sites.append({"line": line, "kind": "bh-executable",
                                   "target": target, "nerve": script_name})
            elif not target.startswith("-"):
                issues.append(f"unregistered-bh-target:{line}:{target}")
        elif Path(name).name in {"bash", "sh"}:
            if "-c" in args:
                index = args.index("-c") + 1
                command = args[index] if index < len(args) else None
                if command is None:
                    issues.append(f"dynamic-shell-string:{line}")
                else:
                    nested_calls, nested_issues, nested_bh_execs, nested_sites = shell_script_calls(
                        command, scripts, names, nesting + 1, engine_aliases)
                    calls.update(nested_calls)
                    issues.extend(f"shell-string:{line}:{issue}" for issue in nested_issues)
                    bh_execs.extend({"line": line, "nested_line": item["line"],
                                     "target": item["target"],
                                     "resolved_name": item.get("resolved_name")}
                                    for item in nested_bh_execs)
                    call_sites.extend({"line": line, "nested_line": item.get("line"),
                                       "kind": "nested-shell", "target": item.get("target"),
                                       "nerve": item.get("nerve")}
                                      for item in nested_sites)
            elif args and registered(args[0]):
                script_name = registered(args[0])
                calls.add(script_name)
                call_sites.append({"line": line, "kind": "shell-script", "nerve": script_name})
            elif args and args[0] is None:
                issues.append(f"dynamic-shell-script:{line}")
        elif name == "eval":
            if any(arg is None for arg in args):
                issues.append(f"dynamic-eval:{line}")
            elif args:
                nested_calls, nested_issues, nested_bh_execs, nested_sites = shell_script_calls(
                    " ".join(args), scripts, names, nesting + 1, engine_aliases)
                calls.update(nested_calls)
                issues.extend(f"eval:{line}:{issue}" for issue in nested_issues)
                bh_execs.extend({"line": line, "nested_line": item["line"],
                                 "target": item["target"],
                                 "resolved_name": item.get("resolved_name")}
                                for item in nested_bh_execs)
                call_sites.extend({"line": line, "nested_line": item.get("line"),
                                   "kind": "eval", "target": item.get("target"),
                                   "nerve": item.get("nerve")}
                                  for item in nested_sites)
        elif name in {"source", "."}:
            if args and registered(args[0]):
                script_name = registered(args[0])
                calls.add(script_name)
                call_sites.append({"line": line, "kind": "shell-import", "nerve": script_name})
            elif not args or args[0] is None:
                issues.append(f"dynamic-shell-import:{line}")
            else:
                issues.append(f"unregistered-shell-import:{line}:{args[0]}")
        elif registered(name):
            script_name = registered(name)
            calls.add(script_name)
            call_sites.append({"line": line, "kind": "shell-script", "nerve": script_name})
        elif Path(name).name not in SAFE_SHELL_BUILTINS:
            issues.append(f"unregistered-shell-command:{line}:{name}")
    return (calls, sorted(set(issues)),
            sorted(bh_execs, key=lambda item: (item["line"], item["target"] or "")),
            sorted(call_sites, key=lambda item: (item["line"], item.get("kind", ""))))




def sha256_bytes(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def normalized_path(value: str) -> str:
    value = value.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return value


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def configure_source_inputs(path: Path) -> None:
    """Resolve explicit, pinned source locators; never rediscover another checkout."""
    global ENGINE_SOURCE, ENGINE_OBSERVATION, ENGINE_ATOMS_RECEIPT
    global ENGINE_QUALIFIED_INTERFACES, SHARED_CONTRACT, SOURCE_INPUTS_CONFIG
    config = read_json(path)
    if config.get("schema") != "bh/nerve-source-inputs/v1":
        raise ValueError("source input locator schema is invalid")
    keys = ("engine_source", "engine_observation", "engine_atoms_receipt",
            "engine_qualified_interfaces", "five_script_contract")
    if any(not isinstance(config.get(key), str) or not config[key] for key in keys):
        raise ValueError("source input locators must be nonempty Work-relative paths")
    values = []
    for key in keys:
        relative = Path(config[key])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"source locator must stay Work-relative: {key}")
        values.append(WORK_ROOT / relative)
    (ENGINE_SOURCE, ENGINE_OBSERVATION, ENGINE_ATOMS_RECEIPT,
     ENGINE_QUALIFIED_INTERFACES, SHARED_CONTRACT) = values
    SOURCE_INPUTS_CONFIG = config


def registry_inputs() -> tuple[dict, dict, bytes, bytes]:
    registry_raw = REGISTRY.read_bytes()
    cli_raw = CLI_PROJECTION.read_bytes()
    from ruamel.yaml import YAML
    import yaml
    registry = YAML(typ="rt").load(registry_raw.decode("utf-8"))
    cli = yaml.safe_load(cli_raw.decode("utf-8"))
    if not isinstance(registry, dict) or not isinstance(registry.get("entries"), list):
        raise ValueError("nerve-registry.yaml must contain entries")
    if not isinstance(cli, dict) or not isinstance(cli.get("entries"), list):
        raise ValueError("bh-subcommands.yaml must contain entries")
    strip_computed_registry_projection(registry)
    return registry, cli, registry_raw, cli_raw


def source_module_map(entries: list[dict]) -> dict[str, str | None]:
    candidates: dict[str, set[str]] = defaultdict(set)
    for entry in entries:
        path = normalized_path(str(entry.get("path") or entry.get("script") or ""))
        if not path.endswith(".py"):
            continue
        module = path[:-3].replace("/", ".")
        if module.endswith(".__init__"):
            module = module[:-9]
        candidates[module].add(entry["name"])
        candidates[Path(path).stem].add(entry["name"])
    return {module: next(iter(names)) if len(names) == 1 else None
            for module, names in candidates.items()}



def dotted(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    return None
def direct_file_targets(function: str, node: ast.Call) -> list[ast.AST]:
    """Return operands, not namespace objects such as ``os``."""
    if function in {"os.replace", "os.rename", "shutil.move", "shutil.copy",
                    "shutil.copy2", "shutil.copyfile"}:
        return list(node.args[:2])
    if function in {"os.remove", "os.unlink", "os.mkdir", "os.makedirs",
                    "os.rmdir", "shutil.rmtree", "os.stat", "os.lstat",
                    "os.listdir", "os.scandir", "os.access", "os.readlink",
                    "os.path.exists", "os.path.isfile", "os.path.isdir"}:
        return list(node.args[:1])
    if function in {"open", "builtins.open"}:
        operand = node.args[0] if node.args else next(
            (keyword.value for keyword in node.keywords if keyword.arg == "file"), None)
        return [operand] if operand is not None else []
    if isinstance(node.func, ast.Attribute):
        targets = [node.func.value]
        if node.func.attr in {"replace", "rename"}:
            targets.extend(node.args[:1])
        return targets
    return []




def is_network_call(function: str) -> bool:
    prefixes = ("urllib.request.", "requests.", "httpx.", "aiohttp.",
                "http.client.", "websocket.")
    return function.startswith(prefixes) and function.rsplit(".", 1)[-1] in {
        "open", "urlopen", "get", "post", "put", "patch", "delete",
        "request", "send", "connect",
    }


def ast_expression(node: ast.AST) -> str | None:
    try:
        return ast.unparse(node)
    except Exception:
        return None

@lru_cache(maxsize=None)
def local_python_module(root: Path, module: str) -> tuple[str | None, bool]:
    """Resolve one local Python module under the bounded Work source roots."""
    parts = module.split(".")
    if not parts or any(not part.isidentifier() for part in parts):
        return None, False
    root = root.resolve()
    relative = Path(*parts)
    expected = relative.with_suffix(".py").as_posix()
    scripts_root = root / ".bh/scripts"
    candidates = (
        scripts_root / relative.with_suffix(".py"),
        root / relative.with_suffix(".py"),
        scripts_root / relative / "__init__.py",
        root / relative / "__init__.py",
    )
    found = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if resolved.is_file() and resolved.suffix == ".py":
            found.add(resolved.relative_to(root).as_posix())
    if scripts_root.is_dir():
        for candidate in scripts_root.rglob(relative.name + ".py"):
            try:
                resolved = candidate.resolve()
                resolved.relative_to(root)
            except (OSError, ValueError):
                continue
            if (resolved.is_file() and resolved.suffix == ".py"
                    and resolved.as_posix().endswith("/" + expected)):
                found.add(resolved.relative_to(root).as_posix())
    if len(found) == 1:
        return next(iter(found)), False
    return None, len(found) > 1


def static_python_path(node: ast.AST, root: Path, root_names: set[str],
                       assignments: dict[str, ast.AST],
                       path_names: set[str], seen: frozenset[str] = frozenset()) -> Path | None:
    """Evaluate only literal, root-relative path expressions used by source loaders."""
    if isinstance(node, ast.Name):
        if node.id in root_names:
            return Path()
        if node.id in assignments and node.id not in seen:
            return static_python_path(assignments[node.id], root, root_names, assignments,
                                      path_names, seen | {node.id})
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return Path(node.value)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left = static_python_path(node.left, root, root_names, assignments, path_names, seen)
        right = static_python_path(node.right, root, root_names, assignments, path_names, seen)
        return left / right if left is not None and right is not None else None
    if isinstance(node, ast.Call):
        function = dotted(node.func)
        if function in {"str", "Path", "pathlib.Path"} or function in path_names:
            return (static_python_path(node.args[0], root, root_names, assignments,
                                       path_names, seen) if node.args else None)
        if function in {"os.path.join", "posixpath.join"} and node.args:
            result = static_python_path(node.args[0], root, root_names, assignments,
                                        path_names, seen)
            for argument in node.args[1:]:
                part = static_python_path(argument, root, root_names, assignments,
                                          path_names, seen)
                if result is None or part is None:
                    return None
                result /= part
            return result
    return None


def local_python_path(root: Path, expression: ast.AST, root_names: set[str],
                      assignments: dict[str, ast.AST], path_names: set[str]) -> tuple[str | None, str]:
    fragment = static_python_path(expression, root, root_names, assignments, path_names)
    if fragment is None:
        return None, "unresolved"
    root = root.resolve()
    candidate = fragment if fragment.is_absolute() else root / fragment
    try:
        resolved = candidate.resolve()
        relative = resolved.relative_to(root)
    except (OSError, ValueError):
        return None, "outside-work-root"
    if resolved.suffix != ".py" or not resolved.is_file():
        return None, "missing-local-python-source"
    return relative.as_posix(), "resolved"



def analyze_python_source(src: str, script: str, scripts: dict[str, str],
                         names: set[str], modules: dict[str, str | None],
                         engine_tools: set[str], engine_aliases: dict[str, str],
                         _helper_stack: tuple[str, ...] = ()) -> tuple[set[str], dict]:
    try:
        tree = ast.parse(src, filename=script)
    except SyntaxError as exc:
        return set(), {"parser": "python-ast", "state": "UNKNOWN",
                       "issues": [f"python-parse-error:{exc.lineno}"],
                       "imports": [], "import_sites": [], "engine_calls": [],
                       "engine_call_sites": [], "bh_executable_calls": [],
                       "call_sites": [], "direct_effects": [],
                       "local_helper_sites": [], "local_helper_closure": []}

    calls, parser_issues, bh_executable_calls, call_sites = python_script_calls(
        src, scripts, names, engine_aliases)
    issues = list(parser_issues)
    imports: set[str] = set()
    import_sites = []
    engine_calls: set[str] = set()
    engine_call_sites = []
    direct_effects = []
    module_aliases = {}
    function_aliases = {}
    for imported in ast.walk(tree):
        if isinstance(imported, ast.Import):
            for alias in imported.names:
                bound = alias.asname or alias.name.split(".")[0]
                module_aliases[bound] = alias.name if alias.asname else alias.name.split(".")[0]
        elif isinstance(imported, ast.ImportFrom) and imported.module:
            for alias in imported.names:
                function_aliases[alias.asname or alias.name] = (
                    f"{imported.module}.{alias.name}")

    def resolve_call_name(name: str) -> str:
        if name in function_aliases:
            return function_aliases[name]
        root, separator, suffix = name.partition(".")
        if separator and root in module_aliases:
            return f"{module_aliases[root]}.{suffix}"
        return name

    path_aliases = {"Path", "pathlib.Path"}
    path_names = set()
    for imported in ast.walk(tree):
        if isinstance(imported, ast.ImportFrom) and imported.module == "pathlib":
            path_aliases.update(alias.asname or alias.name for alias in imported.names
                                if alias.name == "Path")
    for assignment in ast.walk(tree):
        if isinstance(assignment, (ast.Assign, ast.AnnAssign)):
            value = assignment.value
            targets = assignment.targets if isinstance(assignment, ast.Assign) else [assignment.target]
            if isinstance(value, ast.Call) and dotted(value.func) in path_aliases:
                path_names.update(target.id for target in targets if isinstance(target, ast.Name))

    assignments = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign):
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    assignments[target.id] = statement.value
        elif isinstance(statement, ast.AnnAssign) and isinstance(statement.target, ast.Name):
            assignments[statement.target.id] = statement.value
    def is_work_root(expression: ast.AST) -> bool:
        if isinstance(expression, ast.BoolOp) and isinstance(expression.op, ast.Or):
            return is_work_root(expression.values[0])
        if not isinstance(expression, ast.Call):
            return False
        if (isinstance(expression.func, ast.Attribute)
                and expression.func.attr in {"resolve", "expanduser"}
                and not expression.args and not expression.keywords):
            return is_work_root(expression.func.value)
        function = resolve_call_name(dotted(expression.func) or "")
        if function in path_aliases and len(expression.args) == 1 and not expression.keywords:
            return is_work_root(expression.args[0])
        return (function == "os.environ.get" and bool(expression.args)
                and isinstance(expression.args[0], ast.Constant)
                and expression.args[0].value == "WORK_ROOT")

    root_names = {name for name, expression in assignments.items()
                  if expression is not None and is_work_root(expression)}

    def is_path_receiver(expression: ast.AST) -> bool:
        return ((isinstance(expression, ast.Name) and expression.id in path_names)
                or (isinstance(expression, ast.Call) and dotted(expression.func) in path_aliases))
    module_path = normalized_path(script)
    scripts_prefix = ".bh/scripts/"
    if module_path.startswith(scripts_prefix) and module_path.endswith(".py"):
        package = module_path[len(scripts_prefix):-3].split("/")[:-1]
    else:
        package = module_path[:-3].split("/")[:-1] if module_path.endswith(".py") else []

    def import_target(module: str | None, level: int, imported: str | None = None) -> str | None:
        parts = list(package) if level else []
        if level:
            parts = parts[:max(0, len(parts) - level + 1)]
        if module:
            parts.extend(module.split("."))
        if imported:
            parts.extend(imported.split("."))
        return ".".join(part for part in parts if part)

    local_helper_sites = []
    def add_import(name: str | None, line: int, module: str) -> None:
        if name:
            imports.add(name)
            resolution = "resolved"
        elif module in modules:
            issues.append(f"ambiguous-source-import:{line}:{module}")
            resolution = "ambiguous"
        else:
            local_path, ambiguous = local_python_module(WORK_ROOT, module)
            if local_path:
                local_helper_sites.append({
                    "line": line, "kind": "import", "module": module,
                    "path": local_path,
                })
                resolution = "local-source-helper"
            elif ambiguous:
                issues.append(f"ambiguous-local-source-import:{line}:{module}")
                resolution = "ambiguous-local-source"
            else:
                resolution = "not-registered"
        import_sites.append({"line": line, "module": module,
                             "resolved_nerve": name, "resolution": resolution})

    def add_engine_call(public_name: str, line: int) -> None:
        target = engine_aliases.get(public_name, public_name)
        if target in engine_tools or target in names:
            engine_calls.add(target)
            calls.add(target)
            engine_call_sites.append({"line": line, "public_name": public_name,
                                      "nerve_id": target})
            call_sites.append({"line": line, "kind": "engine-tool-call",
                               "public_name": public_name, "nerve": target})
        else:
            issues.append(f"unregistered-engine-tool:{line}:{public_name}")

    symbol_names = {"mcp__bh_engine_" + name.replace(".", "_"): name
                    for name in set(engine_aliases) | engine_tools}
    for symbol, target in list(symbol_names.items()):
        symbol_names[f"tool.{symbol}"] = target
    def register_engine_symbol_alias(local_name: str, source_name: str) -> None:
        target = symbol_names.get(source_name)
        if target:
            symbol_names[local_name] = target

    subprocess_functions = {
        "subprocess.run", "subprocess.call", "subprocess.check_call",
        "subprocess.check_output", "subprocess.Popen",
    }
    local_process_parameters = {}
    function_definitions = {
        node.name: node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    for function in function_definitions.values():
        parameters = [*function.args.posonlyargs, *function.args.args]
        for node in ast.walk(function):
            if (isinstance(node, ast.Call) and node.args
                    and resolve_call_name(dotted(node.func) or "") in subprocess_functions
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id in {parameter.arg for parameter in parameters}):
                local_process_parameters.setdefault(function.name, set()).add(node.args[0].id)

    def wrapper_argument(call: ast.Call, function: ast.AST, parameter: str) -> ast.AST | None:
        parameters = [*function.args.posonlyargs, *function.args.args]
        for keyword in call.keywords:
            if keyword.arg == parameter:
                return keyword.value
        for index, candidate in enumerate(parameters):
            if candidate.arg == parameter and index < len(call.args):
                return call.args[index]
        return None


    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add_import(modules.get(alias.name), node.lineno, alias.name)
                register_engine_symbol_alias(alias.asname or alias.name, alias.name)
            continue
        if isinstance(node, ast.ImportFrom):
            module = import_target(node.module, node.level)
            if module:
                add_import(modules.get(module), node.lineno, module)
            for alias in node.names:
                target = import_target(node.module, node.level, alias.name)
                if target:
                    add_import(modules.get(target), node.lineno, target)
                register_engine_symbol_alias(alias.asname or alias.name, alias.name)
                if module:
                    register_engine_symbol_alias(alias.asname or alias.name, f"{module}.{alias.name}")
            continue
        if not isinstance(node, ast.Call):
            continue

        func = dotted(node.func)
        path_method = (isinstance(node.func, ast.Attribute)
                       and is_path_receiver(node.func.value))
        if func is None and not path_method:
            issues.append(f"dynamic-call-target:{node.lineno}")
        normalized_func = (f"Path.{node.func.attr}" if path_method
                           else resolve_call_name(func or ""))
        line = node.lineno
        if normalized_func in symbol_names:
            add_engine_call(symbol_names[normalized_func], line)
        elif normalized_func in engine_aliases or normalized_func in engine_tools:
            add_engine_call(normalized_func, line)

        if normalized_func in {"eval", "exec"}:
            issues.append(f"dynamic-code-execution:{line}:{normalized_func}")
        elif normalized_func == "getattr" and len(node.args) > 1:
            attribute = node.args[1]
            if not isinstance(attribute, ast.Constant) or not isinstance(attribute.value, str):
                issues.append(f"dynamic-call-target:{line}:getattr")

        if normalized_func.endswith(".import_module") or normalized_func in {
                "import_module", "__import__"}:
            literal = (node.args[0].value if node.args and isinstance(node.args[0], ast.Constant)
                       and isinstance(node.args[0].value, str) else None)
            if literal is None:
                issues.append(f"dynamic-import:{line}")
            else:
                add_import(modules.get(literal), line, literal)
        if normalized_func.endswith(".spec_from_file_location"):
            location = (node.args[1] if len(node.args) > 1 else next(
                (keyword.value for keyword in node.keywords if keyword.arg == "location"), None))
            module_name = (node.args[0].value if node.args
                           and isinstance(node.args[0], ast.Constant)
                           and isinstance(node.args[0].value, str) else None)
            helper_path, path_state = (
                local_python_path(WORK_ROOT, location, root_names, assignments, path_aliases)
                if location is not None else (None, "unresolved"))
            if helper_path:
                local_helper_sites.append({
                    "line": line, "kind": "dynamic-file-loader", "module": module_name,
                    "path": helper_path,
                    "expression": ast_expression(location),
                })
            else:
                issues.append(f"unresolved-local-file-loader:{line}:{path_state}")


        if normalized_func.endswith(".invoke") or normalized_func.endswith(".remote_invoke"):
            nerve_id = None
            for argument in list(node.args) + [keyword.value for keyword in node.keywords]:
                if not isinstance(argument, ast.Dict):
                    continue
                for key, value in zip(argument.keys, argument.values):
                    if (isinstance(key, ast.Constant) and key.value == "nerve_id"
                            and isinstance(value, ast.Constant) and isinstance(value.value, str)):
                        nerve_id = value.value
            if nerve_id is None:
                issues.append(f"dynamic-engine-nerve-target:{line}")
            else:
                add_engine_call(nerve_id, line)

        effect = None
        instance_open = (isinstance(node.func, ast.Attribute) and node.func.attr == "open"
                         and is_path_receiver(node.func.value))
        if normalized_func in {"open", "builtins.open", "Path.open", "pathlib.Path.open"} or instance_open:
            mode_index = 0 if instance_open else 1
            has_mode = len(node.args) > mode_index or any(keyword.arg == "mode" for keyword in node.keywords)
            mode = "r" if not has_mode else (
                node.args[mode_index].value if len(node.args) > mode_index
                and isinstance(node.args[mode_index], ast.Constant) else None)
            for keyword in node.keywords:
                if keyword.arg == "mode":
                    mode = keyword.value.value if isinstance(keyword.value, ast.Constant) else None
            if not isinstance(mode, str):
                effect = "dynamic-file-mode"
            else:
                effect = "local-file-write" if any(char in mode for char in "wax+") else "local-file-read"
        elif normalized_func in {"os.replace", "os.rename"} or (
                isinstance(node.func, ast.Attribute) and node.func.attr in {"replace", "rename"}
                and is_path_receiver(node.func.value)):
            effect = "local-file-write"
        elif normalized_func.endswith((".write_text", ".write_bytes", ".unlink", ".mkdir",
                                       ".rmdir", ".touch")):
            effect = "local-file-write"
        elif normalized_func in {"os.replace", "os.rename", "os.remove", "os.unlink", "os.mkdir",
                                 "os.makedirs", "os.rmdir", "shutil.move", "shutil.copy",
                                 "shutil.copy2", "shutil.copyfile", "shutil.rmtree"}:
            effect = "local-file-write"
        elif normalized_func.endswith((".read_text", ".read_bytes", ".iterdir", ".glob",
                                       ".rglob", ".exists", ".is_file", ".is_dir", ".stat")) \
                or normalized_func in {"os.listdir", "os.scandir", "os.lstat", "os.readlink"}:
            effect = "local-file-read"
        elif is_network_call(normalized_func):
            effect = "network-operation"
        elif normalized_func in {"subprocess.run", "subprocess.call", "subprocess.check_call",
                                 "subprocess.check_output", "subprocess.Popen", "os.system"}:
            first = node.args[0] if node.args else None
            literal_target = None
            script_target = None
            if isinstance(first, (ast.List, ast.Tuple)) and first.elts:
                literal_target = (first.elts[0].value if isinstance(first.elts[0], ast.Constant)
                                  and isinstance(first.elts[0].value, str) else None)
                if len(first.elts) > 1 and literal_target and Path(literal_target).name in {
                        "bash", "sh", "python", "python3"}:
                    script_target = (first.elts[1].value if isinstance(first.elts[1], ast.Constant)
                                     and isinstance(first.elts[1].value, str) else None)
            elif isinstance(first, ast.Constant) and isinstance(first.value, str):
                literal_target = first.value.split()[0] if first.value.split() else None
            registered_target = literal_target == "bh" or any(
                target and (target == path or target.endswith("/" + path))
                for target in (literal_target, script_target) for path in scripts)
            if not registered_target:
                effect = "process-execution"
        if effect:
            operands = (direct_file_targets(normalized_func, node)
                        if effect.startswith(("local-file-", "dynamic-file-"))
                        else list(node.args) + [keyword.value for keyword in node.keywords])
            target_expressions = [
                expression for target in operands
                if (expression := ast_expression(target)) is not None
            ]
            direct_effects.append({
                "line": line, "effect": effect, "call": normalized_func,
                "target_expressions": target_expressions,
            })
            issues.append(f"unwrapped-{effect}:{line}")

        if normalized_func.endswith((".call_tool", ".dispatch_tool", ".invoke_tool")):
            first = node.args[0] if node.args else None
            tool_name = first.value if isinstance(first, ast.Constant) and isinstance(first.value, str) else None
            if tool_name:
                add_engine_call(tool_name, line)
            else:
                issues.append(f"dynamic-engine-tool-target:{line}")

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        function = function_definitions.get(node.func.id)
        if function is None or node.func.id not in local_process_parameters:
            continue
        for parameter in sorted(local_process_parameters[node.func.id]):
            argument = wrapper_argument(node, function, parameter)
            if not isinstance(argument, (ast.List, ast.Tuple)) or len(argument.elts) < 2:
                continue
            executable = dotted(argument.elts[0])
            literal_executable = (argument.elts[0].value
                                  if isinstance(argument.elts[0], ast.Constant)
                                  and isinstance(argument.elts[0].value, str) else None)
            if executable != "sys.executable" and Path(literal_executable or "").name not in {
                    "python", "python3", "bash", "sh"}:
                continue
            helper_path, path_state = local_python_path(
                WORK_ROOT, argument.elts[1], root_names, assignments, path_aliases)
            if helper_path:
                local_helper_sites.append({
                    "line": node.lineno, "kind": "subprocess-wrapper-script",
                    "module": node.func.id, "path": helper_path,
                    "expression": ast_expression(argument.elts[1]),
                })
            elif path_state != "unresolved":
                issues.append(
                    f"unresolved-local-helper-process:{node.lineno}:{path_state}")

    current_script = normalized_path(script)
    helper_stack = _helper_stack + ((current_script,) if current_script else ())
    closure_by_path = {}
    seen_helper_paths = set()
    for site in sorted(local_helper_sites,
                       key=lambda item: (item["path"], item["line"], item["kind"])):
        helper_path = site["path"]
        if helper_path in seen_helper_paths:
            continue
        seen_helper_paths.add(helper_path)
        helper_file = WORK_ROOT / helper_path
        try:
            helper_raw = helper_file.read_bytes()
            helper_sha = sha256_bytes(helper_raw)
            helper_source = helper_raw.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            closure_by_path[helper_path] = {
                "path": helper_path, "sha256": None, "state": "UNKNOWN",
                "issues": [f"source-unavailable:{type(exc).__name__}"],
                "direct_effects": [], "engine_calls": [], "engine_call_sites": [],
                "import_sites": [], "local_helper_sites": [],
            }
            continue
        if helper_path in helper_stack:
            closure_by_path[helper_path] = {
                "path": helper_path, "sha256": helper_sha, "state": "CYCLE_CLOSED",
                "issues": [], "direct_effects": [], "engine_calls": [],
                "engine_call_sites": [], "import_sites": [], "local_helper_sites": [],
            }
            continue
        _helper_calls, helper_observation = analyze_python_source(
            helper_source, helper_path, scripts, names, modules, engine_tools,
            engine_aliases, helper_stack)
        closure_by_path[helper_path] = {
            "path": helper_path, "sha256": helper_sha,
            "state": helper_observation["state"],
            "issues": [issue for issue in helper_observation["issues"]
                       if not issue.startswith("local-helper-source:")],
            "direct_effects": helper_observation["direct_effects"],
            "engine_calls": helper_observation["engine_calls"],
            "engine_call_sites": helper_observation["engine_call_sites"],
            "import_sites": helper_observation["import_sites"],
            "local_helper_sites": helper_observation["local_helper_sites"],
        }
        for nested in helper_observation["local_helper_closure"]:
            closure_by_path.setdefault(nested["path"], nested)
    for helper_path, helper in closure_by_path.items():
        if helper.get("state") == "UNKNOWN":
            issues.append(f"local-helper-source:{helper_path}:UNKNOWN")

    calls.update(imports)
    return calls, {
        "parser": "python-ast",
        "state": "UNKNOWN" if issues else "OBSERVED_STATIC",
        "issues": sorted(set(issues)),
        "imports": sorted(imports),
        "import_sites": sorted(import_sites, key=lambda item: (item["line"], item["module"])),
        "engine_calls": sorted(engine_calls),
        "engine_call_sites": sorted(engine_call_sites,
                                    key=lambda item: (item["line"], item["public_name"], item["nerve_id"])),
        "bh_executable_calls": bh_executable_calls,
        "call_sites": call_sites,
        "direct_effects": sorted(direct_effects,
                                 key=lambda item: (item["line"], item["effect"], item["call"] or "")),
        "local_helper_sites": sorted(local_helper_sites,
                                     key=lambda item: (item["line"], item["kind"], item["path"])),
        "local_helper_closure": [closure_by_path[path] for path in sorted(closure_by_path)],
    }




def load_engine_registration() -> tuple[list[str], dict[str, dict], dict]:
    live = read_json(ENGINE_OBSERVATION)
    live_tools = live.get("tools")
    if not isinstance(live_tools, list) or any(not isinstance(tool, str) for tool in live_tools):
        raise ValueError("engine registration observation requires an exact string tool list")
    source_bytes = {name: (ENGINE_SOURCE / name).read_bytes() for name in ENGINE_SOURCE_FILES}
    trees = {name: ast.parse(raw.decode("utf-8"), filename=name)
             for name, raw in source_bytes.items()}

    def assignments(tree: ast.AST) -> dict[str, ast.AST]:
        values = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        values[target.id] = node.value
        return values

    registry_assignments = assignments(trees["remote_registry.py"])
    nerves_node = registry_assignments.get("DEFAULT_NERVES")
    if not isinstance(nerves_node, (ast.Tuple, ast.List)):
        raise ValueError("engine source DEFAULT_NERVES tuple unavailable")
    contract_tree = trees["contract.py"]
    contract_history = defaultdict(list)
    for node in contract_tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    contract_history[target.id].append((node.lineno, node.value))
    contract_names = {
        name: value.value for name, versions in contract_history.items()
        if name.startswith("TOOL_") and versions
        for value in [versions[-1][1]] if isinstance(value, ast.Constant) and isinstance(value.value, str)
    }

    def resolve_tool_names(node: ast.AST, before_line: int = 10**9) -> list[str]:
        if isinstance(node, ast.Name):
            cutoff = min(before_line, node.lineno) if node.id == "EXACT_TOOLS" else before_line
            versions = [(line, value) for line, value in contract_history.get(node.id, [])
                        if line < cutoff]
            if node.id == "EXACT_TOOLS":
                if not versions:
                    return []
                line, value = versions[-1]
                return resolve_tool_names(value, line)
            if node.id.startswith("TOOL_"):
                return [contract_names[node.id]] if node.id in contract_names else []
            if not versions:
                return []
            line, value = versions[-1]
            return resolve_tool_names(value, line)
        if isinstance(node, (ast.Tuple, ast.List)):
            return [name for child in node.elts for name in resolve_tool_names(child, before_line)]
        if isinstance(node, ast.Starred):
            return resolve_tool_names(node.value, before_line)
        return []

    exact_tools_node = contract_history.get("EXACT_TOOLS", [])[-1][1]
    source_tool_names = sorted(set(resolve_tool_names(exact_tools_node, 10**9)))
    source_hashes = {name: sha256_bytes(raw) for name, raw in source_bytes.items()}
    if source_hashes != SOURCE_INPUTS_CONFIG.get("engine_source_hashes"):
        raise ValueError("engine source does not match the exact configured SHA pins")
    atom_receipt = read_json(ENGINE_ATOMS_RECEIPT)
    qualified_receipt = read_json(ENGINE_QUALIFIED_INTERFACES)
    expected_atoms = {
        "remote.file.append-text": ("R1_TEXT_WRITE", "motor"),
        "remote.file.delete": ("R4_DESTRUCTIVE", "motor"),
        "remote.syncthing.read": ("R0_READ", "sensor"),
    }
    atom_rows = atom_receipt.get("remote_effect_contract", {}).get("operation_bindings", [])
    atom_by_id = {
        row.get("nerve_id"): row for row in atom_rows if isinstance(row, dict)
    }
    observed_atoms = {
        nerve_id: (atom_by_id.get(nerve_id, {}).get("effect_class"),
                   atom_by_id.get(nerve_id, {}).get("unit_kind"))
        for nerve_id in expected_atoms
    }
    qualified_rows = qualified_receipt.get("contract", {}).get("operation_bindings", [])
    qualified_by_id = {
        row.get("nerve_id"): row for row in qualified_rows if isinstance(row, dict)
    }
    if observed_atoms != expected_atoms:
        raise ValueError(f"EngineAtoms receipt mismatch: expected {expected_atoms}, observed {observed_atoms}")
    for nerve_id, pair in expected_atoms.items():
        qualified = qualified_by_id.get(nerve_id, {})
        source = atom_by_id[nerve_id]
        if ((qualified.get("effect_class"), qualified.get("unit_kind")) != pair
                or qualified.get("tool") != source.get("tool")
                or qualified.get("output_schema") != source.get("output_schema")):
            raise ValueError(f"qualified engine binding mismatch for {nerve_id}")

    metadata = {}
    receipt_values = {
        value.value for node in trees["remote_registry.py"].body
        if isinstance(node, ast.FunctionDef) and node.name == "_entry"
        for mapping in ast.walk(node) if isinstance(mapping, ast.Dict)
        for key, value in zip(mapping.keys, mapping.values)
        if isinstance(key, ast.Constant) and key.value == "receipt_contract"
        and isinstance(value, ast.Constant) and isinstance(value.value, str)
    }
    if receipt_values != {"bh/remote-effect-receipt/v0"}:
        raise ValueError("engine source receipt contract is not exact")
    for row in nerves_node.elts:
        if not isinstance(row, (ast.Tuple, ast.List)) or len(row.elts) != 4:
            raise ValueError("engine source DEFAULT_NERVES row must have four columns")
        nerve_id = ast.literal_eval(row.elts[0])
        effect_node = row.elts[1]
        effect_class = effect_node.attr if isinstance(effect_node, ast.Attribute) else None
        unit_kind = ast.literal_eval(row.elts[2])
        output_schema = ast.literal_eval(row.elts[3])
        if not isinstance(nerve_id, str) or not isinstance(effect_class, str):
            raise ValueError("engine source nerve id/effect class is not literal")
        public_candidate = "bh." + nerve_id.replace("-", "_")
        if nerve_id.startswith("remote.claude."):
            public_candidate = "bh." + nerve_id[len("remote.") :].replace("-", "_")
        public_name = public_candidate if public_candidate in source_tool_names else None
        runtime_name = public_name if public_name in live_tools else None
        metadata[nerve_id] = {
            "nerve_id": nerve_id, "effect_class": effect_class,
            "unit_kind": unit_kind, "output_schema": output_schema,
            "receipt_contract": "bh/remote-effect-receipt/v0",
            "source_registration": {
                "path": str((ENGINE_SOURCE / "remote_registry.py").relative_to(WORK_ROOT)),
                "sha256": source_hashes["remote_registry.py"],
                "record": "DEFAULT_NERVES",
            },
            "source_public_tool_name_candidate": public_name,
            "runtime_tool_name": runtime_name,
            "runtime_registration_state": "OBSERVED_REGISTERED" if runtime_name else "NOT_OBSERVED",
        }
        if nerve_id in expected_atoms:
            metadata[nerve_id]["qualified_l0_binding"] = copy.deepcopy(
                qualified_by_id[nerve_id])
    metadata["__atom_receipt__"] = {
        "path": str(ENGINE_ATOMS_RECEIPT.relative_to(WORK_ROOT)),
        "sha256": sha256_bytes(ENGINE_ATOMS_RECEIPT.read_bytes()),
        "state": atom_receipt.get("state"),
        "source_provenance": atom_receipt.get("source_provenance"),
        "source_finding_boundary": atom_receipt.get("contract_binding", {}).get(
            "source_finding_boundary"),
        "operation_bindings": [atom_by_id[name] for name in sorted(expected_atoms)],
    }
    metadata["__qualified_interfaces__"] = {
        "path": str(ENGINE_QUALIFIED_INTERFACES.relative_to(WORK_ROOT)),
        "sha256": sha256_bytes(ENGINE_QUALIFIED_INTERFACES.read_bytes()),
        "schema": qualified_receipt.get("schema"),
        "source": qualified_receipt.get("source"),
        "qualification": qualified_receipt.get("qualification"),
        "serving": qualified_receipt.get("serving"),
        "smoke_evidence": qualified_receipt.get("smoke_evidence", []),
        "selected_atoms": [qualified_by_id[name] for name in sorted(expected_atoms)],
    }
    metadata["__runtime_tools__"] = live_tools
    metadata["__source_tool_names__"] = sorted(source_tool_names)
    metadata["__source_hashes__"] = source_hashes
    metadata["__source_tool_constants__"] = contract_names
    evidence = {
        **live,
        "source_registration": {
            "root": str(ENGINE_SOURCE.relative_to(WORK_ROOT)),
            "files": [
                {"path": str((ENGINE_SOURCE / name).relative_to(WORK_ROOT)),
                 "sha256": source_hashes[name], "bytes": len(source_bytes[name])}
                for name in ENGINE_SOURCE_FILES
            ],
            "nerve_count": len(nerves_node.elts),
            "source_tool_name_count": len(source_tool_names),
            "runtime_tool_count": len(live_tools),
            "runtime_package_version": live.get("package_version"),
        },
    }
    nerve_ids = [key for key in metadata if not key.startswith("__")]
    return nerve_ids, metadata, evidence


def contract_originals() -> dict:
    if SHARED_CONTRACT is None or not SHARED_CONTRACT.is_file():
        return {}
    contract = read_json(SHARED_CONTRACT)
    raw = contract.get("v5_original")
    if not isinstance(raw, str):
        return {}
    return json.loads(raw)


GENERATED_SOURCE_METADATA_FIELDS = {
    "node_kind", "primitive_class", "classification_issues",
    "source_observation", "observed_calls", "observed_call_sites",
    "computed_layer", "computed_depth", "local_helper_closure_refs",
}


def strip_generated_source_metadata(metadata: dict) -> dict:
    """Prune only calculator-generated fields from retained source metadata rows."""
    if not isinstance(metadata, dict):
        return metadata
    for rows in metadata.values():
        if isinstance(rows, dict):
            rows = (rows,)
        if not isinstance(rows, (list, tuple)):
            continue
        for row in rows:
            if isinstance(row, dict):
                for key in GENERATED_SOURCE_METADATA_FIELDS:
                    row.pop(key, None)
    return metadata

def strip_computed_registry_projection(registry: dict) -> None:
    """Discard stale derived payloads after the comment-preserving input parse."""
    for key in ("computed_projection", "layer_map", "nerve_chain"):
        registry.pop(key, None)
    for entry in registry.get("entries", []):
        if not isinstance(entry, dict):
            continue
        for key in GENERATED_SOURCE_METADATA_FIELDS:
            entry.pop(key, None)
        strip_generated_source_metadata(entry.get("source_metadata", {}))


def inventory_source_record(original: dict) -> dict:
    """Keep original inventory metadata, not prior computed observations."""
    discarded = {
        "node_kind", "primitive_class", "classification_issues",
        "source_observation", "observed_calls", "observed_call_sites",
        "computed_layer", "computed_depth", "local_helper_closure_refs",
    }
    record = {}
    for key, value in original.items():
        if key in discarded:
            continue
        if key == "source_metadata":
            value = strip_generated_source_metadata(value)
        record[key] = copy.deepcopy(value)
    return record


def local_python_helper_sources(entries: list[dict]) -> dict[str, dict]:
    """Deduplicate exact helper observations by contained source path and SHA."""
    list_fields = (
        "direct_effects", "engine_calls", "engine_call_sites",
        "import_sites", "local_helper_sites",
    )
    catalog = {}
    for entry in entries:
        observation = entry.get("source_observation", {})
        for helper in observation.get("local_helper_closure", []):
            path = helper.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("local helper observation requires a source path")
            previous = catalog.get(path)
            if previous is None:
                catalog[path] = dict(helper)
                continue
            if previous.get("sha256") != helper.get("sha256"):
                raise ValueError(f"helper source changed during analysis: {path}")
            candidates = (previous, helper)
            best = max(
                candidates,
                key=lambda record: (
                    record.get("state") != "CYCLE_CLOSED",
                    sum(len(record.get(field, [])) for field in list_fields),
                ),
            )
            merged = dict(best)
            states = {record.get("state") for record in candidates}
            merged["state"] = (
                "UNKNOWN" if "UNKNOWN" in states else
                "OBSERVED_STATIC" if "OBSERVED_STATIC" in states else
                "CYCLE_CLOSED"
            )
            merged["issues"] = sorted({
                issue for record in candidates
                for issue in record.get("issues", [])
            })
            for field in list_fields:
                rows = []
                seen = set()
                for record in candidates:
                    for row in record.get(field, []):
                        key = json.dumps(row, sort_keys=True, separators=(",", ":"))
                        if key not in seen:
                            seen.add(key)
                            rows.append(row)
                rows.sort(key=lambda row: (
                    row.get("line", -1) if isinstance(row, dict) else -1,
                    row.get("kind", "") if isinstance(row, dict) else "",
                    row.get("path", "") if isinstance(row, dict) else "",
                    json.dumps(row, sort_keys=True, separators=(",", ":")),
                ))
                merged[field] = rows
            catalog[path] = merged
    return {path: catalog[path] for path in sorted(catalog)}


def compact_local_helper_closures(entries: list[dict]) -> None:
    """Replace repeated nested evidence with references to the source catalog."""
    for entry in entries:
        observation = entry.get("source_observation")
        if not isinstance(observation, dict):
            continue
        closure = observation.pop("local_helper_closure", None)
        if closure is None:
            observation.setdefault("local_helper_closure_refs", [])
            continue
        references = []
        for helper in closure:
            path = helper.get("path")
            if not isinstance(path, str) or not path:
                raise ValueError("local helper closure requires a source path")
            references.append({"path": path, "sha256": helper.get("sha256")})
        observation["local_helper_closure_refs"] = references


def build_inventory(registry: dict, cli: dict, registry_raw: bytes,
                   cli_raw: bytes, engine_tools: list[str],
                   engine_metadata: dict[str, dict], engine_evidence: dict) -> dict:
    inventory: dict[str, dict] = {}
    duplicates = []

    def add(identity: str, origin: str, name: str, metadata: dict | None = None):
        item = inventory.setdefault(identity, {
            "source_identity": identity, "names": [], "origins": [],
            "metadata": {}, "usage_evidence": {
                "declared_calls": [], "observed_calls": [],
                "runtime_registration": "NOT_APPLICABLE", "runtime_invocation": "UNKNOWN",
            },
        })
        if name not in item["names"]:
            item["names"].append(name)
        if origin not in item["origins"]:
            item["origins"].append(origin)
        if metadata:
            item["metadata"].setdefault(origin, inventory_source_record(metadata))
        return item

    for entry in registry["entries"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            duplicates.append({"source": "nerve-registry", "issue": "invalid-entry"})
            continue
        path = normalized_path(str(entry.get("path") or entry.get("script") or ""))
        identity = f"path:{path}" if path else f"nerve-name:{entry['name']}"
        add(identity, "nerve-registry", entry["name"], entry)
        if isinstance(entry.get("calls"), list):
            inventory[identity]["usage_evidence"]["declared_calls"].extend(
                call for call in entry["calls"] if isinstance(call, str))

    for entry in cli.get("entries", []):
        if not isinstance(entry, dict) or not isinstance(entry.get("name"), str):
            duplicates.append({"source": "bh-subcommands", "issue": "invalid-entry"})
            continue
        path = normalized_path(str(entry.get("script") or entry.get("path") or ""))
        identity = f"path:{path}" if path else f"nerve-name:{entry['name']}"
        item = add(identity, "bh-subcommands", entry["name"], entry)
        if isinstance(entry.get("calls"), list):
            item["usage_evidence"]["declared_calls"].extend(
                call for call in entry["calls"] if isinstance(call, str))
    runtime_tools = engine_metadata.get("__runtime_tools__", [])
    source_tool_names = engine_metadata.get("__source_tool_names__", [])
    nerve_for_tool = {
        meta["source_public_tool_name_candidate"]: nerve_id
        for nerve_id, meta in engine_metadata.items()
        if not nerve_id.startswith("__") and meta.get("source_public_tool_name_candidate")
    }
    for nerve_id in engine_tools:
        metadata = engine_metadata.get(nerve_id, {})
        item = add(f"engine-nerve:{nerve_id}", "bh-engine-nerve-registration",
                   nerve_id, metadata)
        public_name = metadata.get("source_public_tool_name_candidate")
        if public_name:
            item["names"].append(public_name)
        item["usage_evidence"]["runtime_registration"] = metadata.get(
            "runtime_registration_state", "NOT_OBSERVED")
        item["usage_evidence"]["runtime_invocation"] = "UNKNOWN"
    for tool_name in sorted(set(source_tool_names) | set(runtime_tools)):
        nerve_id = nerve_for_tool.get(tool_name)
        identity = f"engine-nerve:{nerve_id}" if nerve_id else f"engine-tool:{tool_name}"
        item = add(identity, "bh-engine-tool-registration", tool_name, {
            "source_registration": tool_name in source_tool_names,
            "runtime_registration": tool_name in runtime_tools,
            "nerve_id_binding": nerve_id or "UNKNOWN",
        })
        item["usage_evidence"]["runtime_registration"] = (
            "OBSERVED_REGISTERED" if tool_name in runtime_tools else "NOT_OBSERVED")
        item["usage_evidence"]["runtime_invocation"] = "UNKNOWN"
        if tool_name in runtime_tools:
            item["usage_evidence"]["runtime_registration_evidence"] = {
                "observation_file": str(ENGINE_OBSERVATION.relative_to(WORK_ROOT)),
                "plugin": engine_evidence.get("plugin"),
                "package": engine_evidence.get("package"),
                "package_version": engine_evidence.get("package_version"),
            }

    originals = contract_originals()
    original_sources = {src.get("path"): src for src in originals.get("sources", []) if isinstance(src, dict)}
    for rel in FINCH_SOURCES:
        identity = f"path:{normalized_path(rel)}"
        item = add(identity, "finch-effect-site-source", Path(rel).name, original_sources.get(rel))
        item["metadata"]["finch-effect-site-source"] = original_sources.get(rel, {"source_contract": "five-script source set"})
        item["usage_evidence"]["source_usage"] = "Static use is evaluated below; runtime invocation remains UNKNOWN"

    engine_sources = engine_evidence.get("source_registration", {})
    sources = [
        {
            "name": "nerve-registry",
            "path": str(REGISTRY.relative_to(WORK_ROOT)),
            "sha256": sha256_bytes(registry_raw),
            "bytes": len(registry_raw),
            "line_count": registry_raw.count(b"\n") + bool(registry_raw),
            "entry_count": len(registry.get("entries", [])),
        },
        {
            "name": "bh-subcommands",
            "path": str(CLI_PROJECTION.relative_to(WORK_ROOT)),
            "sha256": sha256_bytes(cli_raw),
            "bytes": len(cli_raw),
            "line_count": cli_raw.count(b"\n") + bool(cli_raw),
            "entry_count": len(cli.get("entries", [])),
        },
        {
            "name": "bh-engine-tool-registrations",
            "source_files": engine_sources.get("files", []),
            "source_nerve_count": len(engine_tools),
            "source_public_tool_name_count": len(source_tool_names),
            "runtime_observation": {
                "path": str(ENGINE_OBSERVATION.relative_to(WORK_ROOT)),
                "sha256": sha256_bytes(ENGINE_OBSERVATION.read_bytes()),
                "bytes": ENGINE_OBSERVATION.stat().st_size,
                "registered_tool_count": len(runtime_tools),
                "package_version": engine_evidence.get("package_version"),
                "scope": "live tool names only; runtime invocation and current source serving state are separate",
            },
        },
        {
            "name": "finch-five-scripts",
            "paths": list(FINCH_SOURCES),
            "entry_count": len(FINCH_SOURCES),
            "original_hashes_from_shared_contract": {
                rel: original_sources.get(rel, {}).get("sha256") for rel in FINCH_SOURCES
            },
        },
    ]
    for item in inventory.values():
        item["names"].sort()
        item["origins"].sort()
        item["usage_evidence"]["declared_calls"] = sorted(set(
            call for call in item["usage_evidence"]["declared_calls"] if isinstance(call, str)))
    return {
        "sources": sources,
        "deduplicated_item_count": len(inventory),
        "items": {key: inventory[key] for key in sorted(inventory)},
        "source_structure_issues": duplicates,
        "historical_tier_metadata_count": sum(
            1 for entry in registry.get("entries", [])
            if isinstance(entry, dict) and "tier" in entry),
        "current_registry_schema_version": registry.get("schema_version"),
    }


def classify_engine_tool(tool: str, metadata: dict) -> tuple[str, str, list[str]]:
    nerve_id = metadata.get("nerve_id")
    if nerve_id != tool:
        return "unclassified", "", ["engine-nerve-id-not-exact"]
    effect_class = metadata.get("effect_class")
    unit_kind = metadata.get("unit_kind")
    if metadata.get("receipt_contract") != "bh/remote-effect-receipt/v0":
        return "unclassified", "", ["engine-source-receipt-contract-missing"]
    if ((effect_class == "R0_READ" and unit_kind == "sensor")
            or (effect_class in {"R1_TEXT_WRITE", "R2_FILE_TRANSFER", "R3_PROCESS",
                                 "R4_DESTRUCTIVE"} and unit_kind == "motor")):
        return "primitive", unit_kind, []
    return "unclassified", "", ["engine-effect-and-unit-kind-conflict"]


def merge_canonical_entries(registry: dict, cli: dict, engine_tools: list[str],
                            engine_metadata: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    by_identity: dict[str, dict] = {}
    issues = []
    registry_is_canonical = registry.get("schema_version") == 5

    def add_metadata(entry: dict, origin: str, record: dict) -> None:
        metadata = entry.setdefault("source_metadata", {})
        records = metadata.setdefault(origin, [])
        if isinstance(records, dict):
            records = [records]
            metadata[origin] = records
        if record not in records:
            records.append(copy.deepcopy(record))

    def source_record(original: dict) -> dict:
        discarded = {
            "source_identity", "source_origins", "source_metadata",
            "node_kind", "primitive_class", "classification_issues",
            "source_observation", "observed_calls", "observed_call_sites",
            "computed_layer", "computed_depth", "cli_entries",
            "local_helper_closure_refs",
        }
        return {
            key: copy.deepcopy(value) for key, value in original.items()
            if key not in discarded
        }

    def canonical_identity(original: dict, origin: str) -> tuple[str, str]:
        path = normalized_path(str(original.get("path") or original.get("script") or ""))
        identity = original.get("source_identity")
        if not isinstance(identity, str) or not identity:
            identity = f"path:{path}" if path else f"name:{original['name']}"
        if origin == "nerve-registry" and not registry_is_canonical:
            identity = f"path:{path}" if path else f"name:{original['name']}"
        return identity, path

    def merge_source(original: dict, origin: str) -> dict | None:
        if not isinstance(original, dict) or not isinstance(original.get("name"), str):
            issues.append({"origin": origin, "issue": "invalid-entry"})
            return None
        identity, path = canonical_identity(original, origin)
        entry = by_identity.get(identity)
        if entry is None:
            discarded = {
                "tier", "layer", "calls", "declared_calls", "script", "cli",
                "node_kind", "primitive_class", "classification_issues",
                "source_observation", "observed_calls", "observed_call_sites",
                "computed_layer", "computed_depth", "source_metadata",
                "local_helper_closure_refs",
            }
            entry = {
                key: copy.deepcopy(value) for key, value in original.items()
                if key not in discarded
            } if origin == "nerve-registry" else {}
            entry["name"] = original["name"]
            entry["path"] = path or None
            entry["source_identity"] = identity
            entry["source_origins"] = list(original.get("source_origins", []))
            entry["source_metadata"] = copy.deepcopy(strip_generated_source_metadata(
                original.get("source_metadata", {})))
            entry["aliases"] = [alias for alias in original.get("aliases", [])
                                if isinstance(alias, str) and alias]
            entry["cli_entries"] = copy.deepcopy(original.get("cli_entries", []))
            by_identity[identity] = entry
        elif origin == "nerve-registry":
            # Two historical labels for one path are one source, not a collision.
            if original["name"] != entry["name"]:
                entry.setdefault("aliases", []).append(original["name"])
            add_metadata(entry, origin, source_record(original))
        elif original["name"] != entry["name"]:
            entry.setdefault("aliases", []).append(original["name"])
        if not (registry_is_canonical and origin == "nerve-registry"):
            entry["source_origins"] = sorted(set(entry.get("source_origins", []) + [origin]))
            add_metadata(entry, origin, source_record(original))
        if origin == "bh-subcommands":
            cli_record = source_record(original)
            cli_record["script"] = path or None
            current = entry.setdefault("cli_entries", [])
            if cli_record not in current:
                current.append(cli_record)
        return entry

    for original in registry.get("entries", []):
        merge_source(original, "nerve-registry")

    if not registry_is_canonical:
        for original in cli.get("entries", []):
            merge_source(original, "bh-subcommands")
    elif not cli.get("generated"):
        issues.append({"origin": "bh-subcommands",
                       "issue": "v5-registry-requires-generated-CLI-projection"})

    for tool in engine_tools:
        metadata = engine_metadata.get(tool, {})
        node_kind, primitive_class, classification_issues = classify_engine_tool(tool, metadata)
        identity = f"engine-nerve:{tool}"
        entry = by_identity.get(identity)
        if entry is None:
            entry = {
                "name": tool, "path": None, "source_identity": identity,
                "source_origins": [], "source_metadata": {}, "aliases": [],
                "cli_entries": [],
            }
            by_identity[identity] = entry
        entry["source_origins"] = sorted(set(
            entry.get("source_origins", []) + ["bh-engine-nerve-registration"]))
        entry.setdefault("source_metadata", {})["engine_nerve_registration"] = copy.deepcopy(metadata)
        entry["node_kind"] = node_kind
        entry["primitive_class"] = primitive_class or None
        entry["classification_issues"] = classification_issues
        entry["source_observation"] = {
            "parser": "bh-engine-source-registry",
            "state": "UNKNOWN" if classification_issues else "OBSERVED_STATIC",
            "issues": classification_issues,
            "source_sha256": metadata.get("source_registration", {}).get("sha256"),
            "runtime_registration_state": metadata.get("runtime_registration_state", "NOT_OBSERVED"),
            "runtime_invocation": "UNKNOWN",
        }
        public_name = metadata.get("source_public_tool_name_candidate")
        if public_name and public_name != entry["name"]:
            entry.setdefault("aliases", []).append(public_name)

    runtime_tools = set(engine_metadata.get("__runtime_tools__", []))
    source_tool_names = set(engine_metadata.get("__source_tool_names__", []))
    mapped_names = {
        engine_metadata[tool].get("source_public_tool_name_candidate")
        for tool in engine_tools
        if engine_metadata.get(tool, {}).get("source_public_tool_name_candidate")
    }
    for tool_name in sorted((runtime_tools | source_tool_names) - mapped_names):
        identity = f"engine-tool:{tool_name}"
        entry = by_identity.get(identity)
        if entry is None:
            entry = {
                "name": tool_name, "path": None, "source_identity": identity,
                "source_origins": [], "source_metadata": {}, "aliases": [],
                "cli_entries": [],
            }
            by_identity[identity] = entry
        entry["source_origins"] = sorted(set(
            entry.get("source_origins", []) + ["bh-engine-tool-registration"]))
        entry.setdefault("source_metadata", {})["bh_engine_tool_registration"] = {
            "source_registration": tool_name in source_tool_names,
            "runtime_registration": tool_name in runtime_tools,
            "nerve_id_binding": "UNKNOWN",
        }
        entry["node_kind"] = "unclassified"
        entry["primitive_class"] = None
        entry["classification_issues"] = ["tool-name-has-no-exact-nerve-id-binding"]
        entry["source_observation"] = {
            "parser": "bh-engine-tool-list", "state": "UNKNOWN",
            "issues": ["tool-name-has-no-exact-nerve-id-binding"],
            "runtime_invocation": "UNKNOWN",
        }

    originals = contract_originals()
    original_sources = {src.get("path"): src for src in originals.get("sources", [])
                        if isinstance(src, dict)}
    for rel in FINCH_SOURCES:
        path = normalized_path(rel)
        identity = f"path:{path}"
        entry = by_identity.get(identity)
        if entry is None:
            entry = {
                "name": Path(path).name, "path": path, "source_identity": identity,
                "source_origins": [], "source_metadata": {}, "aliases": [],
                "cli_entries": [],
            }
            by_identity[identity] = entry
        entry["source_origins"] = sorted(set(
            entry.get("source_origins", []) + ["finch-effect-site-source"]))
        entry.setdefault("source_metadata", {})["finch_effect_site_contract"] = copy.deepcopy(
            original_sources.get(rel, {"path": rel, "original_sha256": "UNKNOWN"}))

    entries = []
    for entry in by_identity.values():
        for key in ("tier", "layer", "calls", "declared_calls"):
            entry.pop(key, None)
        if not entry.get("source_identity", "").startswith("engine-"):
            for key in ("node_kind", "primitive_class", "classification_issues", "source_observation"):
                entry.pop(key, None)
        entry["source_origins"] = sorted(set(entry.get("source_origins", [])))
        entry["aliases"] = sorted(set(
            alias for alias in entry.get("aliases", []) if isinstance(alias, str)
            and alias and alias != entry.get("name")))
        entry["cli_entries"] = sorted(
            entry.get("cli_entries", []),
            key=lambda item: (item.get("name", ""), item.get("script") or ""))
        entries.append(entry)
    names = defaultdict(list)
    for entry in entries:
        names[entry["name"]].append(entry)
    reserved = set(names)
    for name, group in sorted(names.items()):
        if len(group) < 2:
            continue
        for entry in group:
            candidates = [record["name"] for record in entry.get("cli_entries", [])
                          if record.get("name") not in reserved]
            candidate = candidates[0] if candidates else entry["source_identity"]
            if candidate in reserved:
                candidate = entry["source_identity"]
            if candidate in reserved:
                raise ValueError(f"canonical source name collision: {candidate}")
            entry["name"] = candidate
            reserved.add(candidate)
            # Ambiguous historical basenames remain provenance, never aliases.
            entry["aliases"] = [alias for alias in entry["aliases"] if alias != name]
    return sorted(entries, key=lambda entry: (entry.get("name", ""),
                                               entry.get("source_identity", ""))), issues




def compute_graph(entries: list[dict], engine_tools: list[str],
                  engine_metadata: dict[str, dict]) -> tuple[dict, dict]:
    name_counts = defaultdict(int)
    for entry in entries:
        name_counts[entry["name"]] += 1
    name_to_entry = {entry["name"]: entry for entry in entries
                     if name_counts[entry["name"]] == 1}
    duplicate_names = sorted(name for name, count in name_counts.items() if count > 1)
    scripts = {
        normalized_path(entry["path"]): entry["name"]
        for entry in entries if entry.get("path") and name_counts[entry["name"]] == 1
    }
    modules = source_module_map([
        entry for entry in entries if name_counts[entry["name"]] == 1
    ])
    all_names = set(name_to_entry)
    for entry in name_to_entry.values():
        all_names.update(alias for alias in entry.get("aliases", []) if isinstance(alias, str))
    engine_aliases = {
        metadata["source_public_tool_name_candidate"]: nerve_id
        for nerve_id, metadata in engine_metadata.items()
        if not nerve_id.startswith("__") and metadata.get("source_public_tool_name_candidate")
    }
    engine_set = set(engine_tools) | set(engine_metadata.get("__runtime_tools__", [])) | set(
        engine_metadata.get("__source_tool_names__", []))
    nodes = {}
    original_hashes = {
        src.get("path"): src.get("sha256")
        for src in contract_originals().get("sources", []) if isinstance(src, dict)
    }
    for entry in entries:
        name = entry["name"]
        if name in nodes:
            continue
        if name not in name_to_entry:
            nodes[name] = {
                "name": name, "node_kind": "unclassified", "primitive_class": None,
                "observed_calls": [], "observed_call_sites": [],
                "source_observation": {
                    "parser": None, "state": "UNKNOWN",
                    "issues": ["duplicate-canonical-name"], "runtime_invocation": "UNKNOWN",
                },
            }
            continue
        path = normalized_path(str(entry.get("path") or ""))
        calls: set[str] = set()
        observed_call_sites = []
        observation = {
            "parser": None, "state": "UNKNOWN", "issues": [], "imports": [],
            "import_sites": [], "engine_calls": [], "engine_call_sites": [],
            "bh_executable_calls": [], "call_sites": [], "direct_effects": [],
        }
        if not path and isinstance(entry.get("source_observation"), dict):
            observation = copy.deepcopy(entry["source_observation"])
        source_text = None

        if path:
            source_path = WORK_ROOT / path
            try:
                mode = source_path.stat().st_mode
                if not stat.S_ISREG(mode):
                    raise OSError("not-regular-file")
                raw = source_path.read_bytes()
                source_hash = sha256_bytes(raw)
                src = raw.decode("utf-8")
                source_text = src
                if path.endswith(".py") or (src.startswith("#!") and "python" in src.splitlines()[0]):
                    observed_calls, observation = analyze_python_source(
                        src, path, scripts, all_names, modules, engine_set, engine_aliases)
                elif path.endswith(".sh") or (src.startswith("#!") and any(
                        shell in src.splitlines()[0] for shell in ("/sh", "/bash", "env bash", "env sh"))):
                    observed_calls, shell_issues, bh_calls, call_sites = shell_script_calls(
                        src, scripts, all_names, engine_aliases=engine_aliases)
                    observation = {
                        "parser": "tree-sitter-bash",
                        "state": "UNKNOWN" if shell_issues else "OBSERVED_STATIC",
                        "issues": shell_issues, "imports": [],
                        "import_sites": [site for site in call_sites if site.get("kind") == "shell-import"],
                        "engine_calls": sorted({site["nerve"] for site in call_sites
                                                if site.get("kind") == "bh-executable"
                                                and site.get("nerve") in engine_set}),
                        "engine_call_sites": [],
                        "bh_executable_calls": bh_calls, "call_sites": call_sites,
                        "direct_effects": [],
                    }
                else:
                    observed_calls = set()
                    observation = {
                        "parser": None, "state": "UNKNOWN",
                        "issues": ["unsupported-source-language"], "imports": [],
                        "import_sites": [], "engine_calls": [], "engine_call_sites": [],
                        "bh_executable_calls": [], "call_sites": [], "direct_effects": [],
                    }
                calls.update(observed_calls)
                observation["source_sha256"] = source_hash
                if path in original_hashes:
                    observation["original_source_sha256"] = original_hashes[path]
                    observation["current_matches_original"] = source_hash == original_hashes[path]
                observed_call_sites = observation.get("call_sites", [])
            except (OSError, UnicodeError) as exc:
                observation["issues"].append(f"source-unavailable:{type(exc).__name__}")

        source_observation = entry.get("source_observation")
        if isinstance(source_observation, dict) and source_observation.get("state") == "UNKNOWN":
            observation["issues"].extend(source_observation.get("issues", []))
        observation["issues"] = sorted(set(observation.get("issues", [])))
        if calls:
            kind, primitive_class = "composition", None
        elif entry.get("node_kind") == "primitive":
            kind, primitive_class = "primitive", entry.get("primitive_class")
        else:
            kind, primitive_class = "unclassified", None
            observation["issues"].append("unclassified-leaf-is-not-an-atomic-primitive")
        observation["issues"] = sorted(set(observation.get("issues", [])))
        if observation["issues"]:
            observation["state"] = "UNKNOWN"
        else:
            observation["state"] = "OBSERVED_STATIC"
        observation["runtime_invocation"] = "UNKNOWN"
        nodes[name] = {
            "name": name, "node_kind": kind, "primitive_class": primitive_class,
            "aliases": entry.get("aliases", []),
            "observed_calls": sorted(calls), "observed_call_sites": observed_call_sites,
            "source_observation": observation,
        }

    resolver_path = Path(__file__).with_name("nerve-manifest-lint.py")
    spec = importlib.util.spec_from_file_location("nerve_manifest_lint", resolver_path)
    if spec is None or spec.loader is None:
        raise ImportError("nerve-manifest-lint.py loader unavailable")
    resolver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(resolver)
    graph_entries = [{
        "name": name, "node_kind": node["node_kind"],
        "primitive_class": node["primitive_class"],
        "aliases": node["aliases"],
        "observed_calls": node["observed_calls"],
        "source_observation": node["source_observation"],
    } for name, node in nodes.items()]
    projection = resolver.compute_layers({"entries": graph_entries})
    for name, node in nodes.items():
        node["observed_calls"] = projection["dependencies"].get(name, node["observed_calls"])
    if duplicate_names:
        projection["issues"]["__inventory__"] = [
            f"duplicate-canonical-name:{name}" for name in duplicate_names]
    invalidate_source_layers(projection, nodes)
    return projection, nodes


def inventory_report(registry: dict, cli: dict, registry_raw: bytes,
                     cli_raw: bytes, engine_tools: list[str],
                     engine_metadata: dict[str, dict], engine_evidence: dict) -> tuple[dict, list[dict], dict]:
    inventory = build_inventory(registry, cli, registry_raw, cli_raw,
                                engine_tools, engine_metadata, engine_evidence)
    entries, merge_issues = merge_canonical_entries(registry, cli, engine_tools, engine_metadata)
    projection, nodes = compute_graph(entries, engine_tools, engine_metadata)
    for entry in entries:
        node = nodes.get(entry["name"])
        if node is None:
            entry["node_kind"] = "unclassified"
            entry["primitive_class"] = None
            entry["observed_calls"] = []
            entry["observed_call_sites"] = []
            entry["source_observation"] = {
                "parser": None, "state": "UNKNOWN",
                "issues": ["duplicate-canonical-name"],
                "runtime_invocation": "UNKNOWN",
            }
            entry["computed_layer"] = "UNKNOWN"
            entry["computed_depth"] = None
            continue
        entry["node_kind"] = node["node_kind"]
        entry["primitive_class"] = node["primitive_class"]
        entry["observed_calls"] = node["observed_calls"]
        entry["observed_call_sites"] = node["observed_call_sites"]
        entry["source_observation"] = node["source_observation"]
        entry["computed_layer"] = projection["layers"].get(entry["name"], "UNKNOWN")
        entry["computed_depth"] = projection["depths"].get(entry["name"])
        inventory_item = inventory["items"].get(entry.get("source_identity"))
        if inventory_item is not None:
            evidence = inventory_item["usage_evidence"]
            evidence["observed_calls"] = node["observed_calls"]
            evidence["observed_call_sites"] = node["observed_call_sites"]
            evidence["source_observation_state"] = node["source_observation"].get("state")
            evidence["runtime_invocation"] = "UNKNOWN"



    source_reports = {}
    for rel in FINCH_SOURCES:
        path = WORK_ROOT / rel
        try:
            raw = path.read_bytes()
            lines = raw.decode("utf-8").splitlines()
            entry = next((e for e in entries if normalized_path(str(e.get("path") or "")) == rel), None)
            node = nodes.get(entry["name"], {}) if entry else {}
            source_reports[rel] = {
                "current_sha256": sha256_bytes(raw),
                "current_bytes": len(raw),
                "current_line_count": len(lines),
                "original_sha256": next((s.get("sha256") for s in contract_originals().get("sources", [])
                                         if s.get("path") == rel), None),
                "current_matches_original": next((s.get("sha256") == sha256_bytes(raw)
                                                   for s in contract_originals().get("sources", [])
                                                   if s.get("path") == rel), None),
                "source_observation": node.get("source_observation"),
            }
        except (OSError, UnicodeError) as exc:
            source_reports[rel] = {"current_state": "UNKNOWN", "issue": type(exc).__name__}
    effect_counts = defaultdict(int)
    for node in nodes.values():
        for effect in node["source_observation"].get("direct_effects", []):
            effect_counts[effect["effect"]] += 1
    originals = contract_originals()
    live_tools = engine_metadata.get("__runtime_tools__", [])
    source_tool_names = engine_metadata.get("__source_tool_names__", [])
    report = {
        "schema": "bh/nerve-inventory/v3",
        "selected_harness_revision": "316766540056f2a22780e39037bbd4bb2d70beaa99788bcc6df6992cae2a25c8",
        "source_contract_revision": "479dec85888ce391b86b533637eab2c1f5171c5f081db2d697808a01bf21895a",
        "selected_harness_rule": "GLOBAL.md R131L132",
        "canonical_registry": str(REGISTRY.relative_to(WORK_ROOT)),
        "local_python_helper_sources": local_python_helper_sources(entries),
        "inventory": inventory,
        "five_script_original_contract": {
            "schema": originals.get("schema"),
            "sources": originals.get("sources", []),
            "source_count": len(originals.get("sources", [])),
            "original_effect_sites": originals.get("effect_sites"),
            "implementation_changed_claim": originals.get("implementation_changed"),
            "panel_original_sha256": next((source.get("sha256") for source in originals.get("sources", [])
                                           if source.get("path") == ".bh/scripts/po/panel.py"), None),
        },
        "registry_merge_issues": merge_issues,

        "computed": {
            "algorithm": "depth=0 only for explicitly classified atomic sensor/motor; composition=1+max(children); no cap",
            "layers": projection["layers"], "depths": projection["depths"],
            "dependencies": projection["dependencies"], "issues": projection["issues"],
            "unresolved": projection["unresolved"], "over_l3": projection["over_l3"],
            "counts_by_layer": {
                f"L{i}": sum(1 for level in projection["layers"].values() if level == f"L{i}")
                for i in range(4)
            },
        },
        "source_observations": source_reports,
        "source_effect_counts": dict(sorted(effect_counts.items())),
        "source_usage_evidence": {
            name: {
                "source_observed_calls": node["observed_calls"],
                "imports": node["source_observation"].get("imports", []),
                "engine_calls": node["source_observation"].get("engine_calls", []),
                "source_state": node["source_observation"].get("state"),
                "runtime_invocation": "UNKNOWN",
            }
            for name, node in sorted(nodes.items())
        },

        "runtime_registration_evidence": {
            "source": str(ENGINE_OBSERVATION.relative_to(WORK_ROOT)),
            "sha256": sha256_bytes(ENGINE_OBSERVATION.read_bytes()),
            "runtime_tool_count": len(live_tools),
            "source_package_tool_name_count": len(source_tool_names),
            "source_nerve_count": len(engine_tools),
            "runtime_invocation": "UNKNOWN; registration listing is not invocation evidence",
            "unbound_runtime_tool_names": sorted(set(live_tools) - {
                meta.get("runtime_tool_name") for nerve_id, meta in engine_metadata.items()
                if not nerve_id.startswith("__") and meta.get("runtime_tool_name")
            }),
            "policy_note": {
                "bh.remote.file.delete": "source-registered R4_DESTRUCTIVE; current policy excludes it from BH_FLOOR/provider trusted effects",
            },
        },
    }
    report["manual_examples"] = MANUAL_EXAMPLES
    report["manual_examples_status"] = "MANUALLY_REASONED_NOT_EXECUTED"
    receipt = read_json(ENGINE_ATOMS_RECEIPT)
    expected_atoms = {
        "remote.file.append-text": ("R1_TEXT_WRITE", "motor"),
        "remote.file.delete": ("R4_DESTRUCTIVE", "motor"),
        "remote.syncthing.read": ("R0_READ", "sensor"),
    }
    operation_bindings = receipt.get("remote_effect_contract", {}).get("operation_bindings", [])
    engine_atoms = [
        binding for binding in operation_bindings
        if isinstance(binding, dict) and binding.get("nerve_id") in expected_atoms
    ]
    observed_atoms = {
        binding.get("nerve_id"): (binding.get("effect_class"), binding.get("unit_kind"))
        for binding in engine_atoms
    }
    if observed_atoms != expected_atoms:
        raise ValueError(f"EngineAtoms receipt mismatch: expected {expected_atoms}, observed {observed_atoms}")
    input_hashes = {
        "nerve-registry": sha256_bytes(registry_raw),
        "bh-subcommands": sha256_bytes(cli_raw),
        "engine-registration-observation": sha256_bytes(ENGINE_OBSERVATION.read_bytes()),
        "engine-source-files": {
            row["path"]: row["sha256"]
            for source in inventory["sources"] if source["name"] == "bh-engine-tool-registrations"
            for row in source.get("source_files", [])
        },
        "finch-five-scripts": {
            path: value.get("current_sha256")
            for path, value in source_reports.items()
        },
        "local-helper-source-files": {
            helper["path"]: helper["sha256"]
            for entry in entries
            for helper in entry.get("source_observation", {}).get("local_helper_closure", [])
            if helper.get("sha256")
        },
        "engine-atoms-receipt": sha256_bytes(ENGINE_ATOMS_RECEIPT.read_bytes()),
        "engine-qualified-interfaces": sha256_bytes(ENGINE_QUALIFIED_INTERFACES.read_bytes()),
        "shared-contract": sha256_bytes(SHARED_CONTRACT.read_bytes()),
        "source-input-locators": sha256_bytes(json.dumps(
            SOURCE_INPUTS_CONFIG, sort_keys=True, separators=(",", ":")).encode()),
    }
    report["input_hashes"] = input_hashes
    report["engine_atoms_receipt"] = {
        "path": str(ENGINE_ATOMS_RECEIPT.relative_to(WORK_ROOT)),
        "sha256": input_hashes["engine-atoms-receipt"],
        "state": receipt.get("state"),
        "source_root": receipt.get("source_provenance", {}).get("canonical_source_root"),
        "preimage_head": receipt.get("source_provenance", {}).get("preimage_head"),
        "exact_atoms": engine_atoms,
        "source_finding_boundary": receipt.get("contract_binding", {}).get("source_finding_boundary"),
        "runtime_invocation": "UNKNOWN",
    }
    report["engine_l0_qualification"] = {
        **engine_metadata.get("__qualified_interfaces__", {}),
        "runtime_invocation": "UNKNOWN",
        "deployed_server_tools": False,
    }
    r5_names = {
        "bh_number_obsidian_max_sensor.py",
        "bh_number_notion_max_sensor.py",
        "bh_number_state_motor.py",
        "bh_number_allocator.py",
    }
    report["formal_r5_entries"] = [
        {
            "name": entry.get("name"),
            "path": entry.get("path"),
            "source_identity": entry.get("source_identity"),
            "computed_layer": entry.get("computed_layer", "UNKNOWN"),
            "source_observation": entry.get("source_observation", {}),
            "usage_evidence": inventory["items"].get(
                entry.get("source_identity"), {}).get("usage_evidence", {}),
        }
        for entry in entries if entry.get("name") in r5_names
    ]
    report["input_hashes"] = input_hashes
    return report, entries, nodes


def dump_yaml(data) -> bytes:
    from ruamel.yaml import YAML
    import io
    y = YAML(typ="rt")
    y.width = 110
    stream = io.StringIO()
    y.dump(data, stream)
    return stream.getvalue().encode("utf-8")


def atomic_replace(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_name, path)
        dir_fd = os.open(path.parent, os.O_DIRECTORY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass
        raise


def project_cli_registry(canonical: dict, registry_sha: str, cli: dict | None = None) -> dict:
    entries = []
    for entry in canonical["entries"]:
        for cli_entry in entry.get("cli_entries", []):
            if not isinstance(cli_entry, dict) or not isinstance(cli_entry.get("name"), str):
                continue
            projected = copy.deepcopy(cli_entry)
            projected["script"] = entry.get("path")
            projected.pop("calls", None)
            projected["observed_calls"] = list(entry.get("observed_calls", []))
            projected.pop("tier", None)
            projected.pop("layer", None)
            entries.append(projected)
    names = [entry["name"] for entry in entries]
    if len(names) != len(set(names)):
        raise ValueError("CLI projection contains duplicate command names")
    projection = copy.deepcopy(cli) if isinstance(cli, dict) else {}
    projection["schema_version"] = 2
    projection["generated"] = True
    projection["generated_from"] = ".bh/registry/nerve-registry.yaml"
    projection["generated_from_sha256"] = registry_sha
    policy = copy.deepcopy(projection.get("policy", {}))
    policy.setdefault("dispatch", "BH_ROUTED=1 exec bash <script> <args>")
    policy["authority"] = "Compatibility projection only; nerve-registry.yaml is sole source of truth."
    projection["policy"] = policy
    projection["entries"] = sorted(entries, key=lambda item: item["name"])
    return projection


def stage_bytes(path: Path, raw: bytes) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return tmp_name


def fsync_directory(path: Path) -> None:
    dir_fd = os.open(path, os.O_DIRECTORY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def commit_registry_projection(registry_output: bytes, cli_output: bytes,
                               old_registry: bytes, old_cli: bytes) -> None:
    registry_stage = stage_bytes(REGISTRY, registry_output)
    try:
        cli_stage = stage_bytes(CLI_PROJECTION, cli_output)
    except BaseException:
        os.unlink(registry_stage)
        raise
    try:
        os.replace(registry_stage, REGISTRY)
        fsync_directory(REGISTRY.parent)
        os.replace(cli_stage, CLI_PROJECTION)
        fsync_directory(CLI_PROJECTION.parent)
    except BaseException as exc:
        try:
            atomic_replace(REGISTRY, old_registry)
            atomic_replace(CLI_PROJECTION, old_cli)
        except BaseException as rollback_exc:
            raise RuntimeError(
                f"registry projection commit failed ({type(exc).__name__}); "
                f"rollback failed ({type(rollback_exc).__name__})") from rollback_exc
        raise
    finally:
        for staged in (registry_stage, cli_stage):
            try:
                os.unlink(staged)
            except FileNotFoundError:
                pass



def write_registry_cas(registry: dict, cli: dict, registry_raw: bytes,
                       cli_raw: bytes, entries: list[dict], report: dict,
                       expected_registry_sha: str, expected_cli_sha: str) -> dict:
    if (sha256_bytes(registry_raw) != expected_registry_sha
            or sha256_bytes(cli_raw) != expected_cli_sha):
        raise ValueError("CAS conflict: expected hashes do not match the observed input snapshots")
    lock_path = REGISTRY.with_suffix(REGISTRY.suffix + ".lock")
    with lock_path.open("a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        helper_sources = report.get("local_python_helper_sources")
        if helper_sources is None:
            helper_sources = local_python_helper_sources(entries)
        helper_pins = {}
        for entry in entries:
            for helper in entry.get("source_observation", {}).get("local_helper_closure", []):
                path, expected = helper["path"], helper.get("sha256")
                if not expected:
                    continue
                if path in helper_pins and helper_pins[path] != expected:
                    raise ValueError(f"helper source changed during analysis: {path}")
                helper_pins[path] = expected
        for path, helper in helper_sources.items():
            expected = helper.get("sha256")
            if not expected:
                continue
            if path in helper_pins and helper_pins[path] != expected:
                raise ValueError(f"helper source changed during analysis: {path}")
            helper_pins[path] = expected
        for path, expected in helper_pins.items():
            source = (WORK_ROOT / path).resolve()
            source.relative_to(WORK_ROOT.resolve())
            if sha256_bytes(source.read_bytes()) != expected:
                raise ValueError(f"helper source changed before registry commit: {path}")
        for entry in entries:
            expected_source = entry.get("source_observation", {}).get("source_sha256")
            if expected_source and entry.get("path"):
                if sha256_bytes((WORK_ROOT / entry["path"]).read_bytes()) != expected_source:
                    raise ValueError(f"source changed before registry commit: {entry['path']}")
        if ENGINE_SOURCE is not None:
            for name, expected_source in SOURCE_INPUTS_CONFIG["engine_source_hashes"].items():
                if sha256_bytes((ENGINE_SOURCE / name).read_bytes()) != expected_source:
                    raise ValueError(f"engine source changed before registry commit: {name}")
        current_registry = REGISTRY.read_bytes()
        current_cli = CLI_PROJECTION.read_bytes()
        if (sha256_bytes(current_registry) != expected_registry_sha
                or sha256_bytes(current_cli) != expected_cli_sha):
            raise ValueError("CAS conflict while acquiring registry lock")
        canonical = registry
        if not isinstance(canonical, dict) or not isinstance(canonical.get("entries"), list):
            raise ValueError("CAS writer requires a valid canonical registry mapping and entry list")
        canonical["schema_version"] = 5
        canonical["schema_changelog"] = (
            "v5 (2026-11-22): sole canonical registry; four-source deduplicated inventory; "
            "source-observed Python/shell/CLI/import/tool edges; computed L0-L3 only; "
            "UNKNOWN, cycles, and depth>3 explicit; runtime invocation remains UNKNOWN."
        )
        canonical.pop("layer_map", None)
        canonical.pop("nerve_chain", None)
        compact_local_helper_closures(entries)
        canonical["entries"] = entries
        canonical["computed_projection"] = {
            "algorithm": report["computed"]["algorithm"],
            "layers": report["computed"]["layers"],
            "depths": report["computed"]["depths"],
            "dependencies": report["computed"]["dependencies"],
            "issues": report["computed"]["issues"],
            "unresolved": report["computed"]["unresolved"],
            "over_l3": report["computed"]["over_l3"],
        }
        prior_inventory = canonical.get("source_inventory") or {}
        historical_tier_count = max(
            prior_inventory.get("historical_tier_metadata_count", 0),
            report["inventory"]["historical_tier_metadata_count"],
        )
        source_inventory = (
            prior_inventory if isinstance(prior_inventory, dict) else {}
        )
        source_inventory.update({
            "schema": "bh/nerve-source-inventory/v1",
            # Self hashes belong to the external CAS receipt, not their own payload.
            "sources": [source for source in report["inventory"]["sources"]
                        if source["name"] not in {"nerve-registry", "bh-subcommands"}],
            "canonical_inputs": [str(REGISTRY.relative_to(WORK_ROOT)),
                                 str(CLI_PROJECTION.relative_to(WORK_ROOT))],
            "deduplicated_item_count": report["inventory"]["deduplicated_item_count"],
            "historical_tier_metadata_count": historical_tier_count,
            "input_hashes": {name: value for name, value in report["input_hashes"].items()
                             if name not in {"nerve-registry", "bh-subcommands"}},
            "runtime_invocation": "UNKNOWN",
            "local_python_helper_sources": helper_sources,
        })
        canonical["source_inventory"] = source_inventory
        registry_output = dump_yaml(canonical)
        registry_output_sha = sha256_bytes(registry_output)
        cli_projection = project_cli_registry(canonical, registry_output_sha, cli)
        cli_output = dump_yaml(cli_projection)
        if registry_output != current_registry or cli_output != current_cli:
            commit_registry_projection(
                registry_output, cli_output, current_registry, current_cli)
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
    return {
        "registry_path": str(REGISTRY.relative_to(WORK_ROOT)),
        "registry_sha256_before": expected_registry_sha,
        "registry_sha256_after": registry_output_sha,
        "cli_projection_path": str(CLI_PROJECTION.relative_to(WORK_ROOT)),
        "cli_sha256_before": expected_cli_sha,
        "cli_sha256_after": sha256_bytes(cli_output),
        "entries": len(entries),
        "cas": "committed",
    }


def invalidate_source_layers(projection: dict, nodes: dict) -> None:
    """Fail closed across unknown source sites and every dependent caller."""
    parents = {name: set() for name in nodes}
    for name, node in nodes.items():
        for child in node["observed_calls"]:
            if child in parents:
                parents[child].add(name)
    pending = deque()
    affected = set()
    for name, node in nodes.items():
        if node["source_observation"]["state"] == "UNKNOWN":
            for issue in node["source_observation"]["issues"]:
                detail = f"source-observation:{issue}"
                items = projection["issues"].setdefault(name, [])
                if detail not in items:
                    items.append(detail)
            affected.add(name)
            pending.append(name)
    while pending:
        child = pending.popleft()
        for parent in sorted(parents[child]):
            detail = f"unresolved-source-dependency:{child}"
            issues = projection["issues"].setdefault(parent, [])
            if detail not in issues:
                issues.append(detail)
            if parent not in affected:
                affected.add(parent)
                pending.append(parent)
    for name in affected:
        projection["layers"].pop(name, None)
        projection["depths"].pop(name, None)
    projection["unresolved"] = sorted(set(nodes) - projection["layers"].keys())
    projection["over_l3"] = [name for name in projection["over_l3"] if name not in affected]



def main() -> int:
    ap = argparse.ArgumentParser(
        description="Observe four inventory sources and compute the canonical source graph.")
    ap.add_argument("--json", action="store_true", help="write the complete static report as JSON")
    ap.add_argument("--lint", action="store_true", help="exit nonzero when source graph has unresolved nodes")
    ap.add_argument("--write", action="store_true",
                    help="CAS-write computed entries to nerve-registry.yaml and refresh its CLI projection")
    ap.add_argument("--expected-registry-sha", help="required CAS precondition for --write")
    ap.add_argument("--expected-cli-sha", help="required CAS precondition for --write")
    ap.add_argument("--result-json", help="atomically write the complete report to this path")
    ap.add_argument("--source-inputs", type=Path, default=SOURCE_INPUTS,
                    help="Work-relative source locators and exact Engine SHA pins")
    args = ap.parse_args()

    try:
        configure_source_inputs(args.source_inputs)
        registry, cli, registry_raw, cli_raw = registry_inputs()
        engine_tools, engine_metadata, engine_evidence = load_engine_registration()
        report, entries, nodes = inventory_report(
            registry, cli, registry_raw, cli_raw, engine_tools, engine_metadata, engine_evidence)
        report["work_root"] = str(WORK_ROOT)
        report["state"] = "STATIC_SOURCE_GRAPH_COMPUTED"
        report["input_hashes"] = {
            **report["input_hashes"],
            "nerve-registry": sha256_bytes(registry_raw),
            "bh-subcommands": sha256_bytes(cli_raw),
        }
        if args.write:
            if not args.expected_registry_sha or not args.expected_cli_sha:
                raise ValueError("--write requires --expected-registry-sha and --expected-cli-sha")
            if report["registry_merge_issues"]:
                raise ValueError(f"registry merge issues block CAS write: {report['registry_merge_issues']}")
            if report["inventory"]["source_structure_issues"]:
                raise ValueError(
                    "invalid source inventory blocks CAS write: "
                    f"{report['inventory']['source_structure_issues']}")
            report["write_result"] = write_registry_cas(
                registry, cli, registry_raw, cli_raw, entries, report,
                args.expected_registry_sha, args.expected_cli_sha)
        if args.lint:
            report["lint"] = {
                "ok": not report["computed"]["unresolved"]
                and not report["computed"]["issues"]
                and not report["registry_merge_issues"]
                and not report["inventory"]["source_structure_issues"],
                "unresolved_count": len(report["computed"]["unresolved"]),
                "issue_node_count": len(report["computed"]["issues"]),
            }
        if args.result_json:
            result_path = Path(args.result_json).expanduser()
            report["result_json_path"] = str(result_path)
            atomic_replace(result_path, (json.dumps(
                report, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        if args.json:
            json.dump(report, sys.stdout, ensure_ascii=False, indent=2, sort_keys=True)
            sys.stdout.write("\n")
        else:
            computed = report["computed"]
            counts = " ".join(
                f"L{i}={computed['counts_by_layer'][f'L{i}']}" for i in range(4))
            print(f"entries={len(entries)} {counts} "
                  f"unresolved={len(computed['unresolved'])} over_l3={len(computed['over_l3'])}")
            print(f"registry={REGISTRY} graph=source-observed runtime-invocation=UNKNOWN")
            if "write_result" in report:
                print(f"CAS committed registry_sha256={report['write_result']['registry_sha256_after']}")
            if args.result_json:
                print(f"report={args.result_json}")
        if args.lint and not report["lint"]["ok"]:
            return 1
        return 0
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, ImportError) as exc:
        print(f"nerve-layer-compute: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
