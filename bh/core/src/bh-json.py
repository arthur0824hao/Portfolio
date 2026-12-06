#!/usr/bin/env python3
"""bh-json.py — a discoverable, READ-ONLY JSON inspect/query nerve. No jq, no dependencies.

Finch.BH.JSONInspectNerveGap.20260714 (Aster directive). `jq` is not installed on this box, and
`bh find-nerve json` returns 138 hits purely because other nerves mention `--json` in their descriptions —
i.e. the search is loud but empty, which is worse than silent: it looks like a nerve exists. Agents were
falling back to ad-hoc `python3 -c` one-liners (or to domain-specific readers like `bh wpt-bundle`) every time
they needed to read one field out of a JSON file.

READ-ONLY by construction: it opens files, prints, and exits. It never writes, never mutates, never shells out.

PATH SYNTAX — dot/bracket, with or without the leading dot:
    .nodes[0].owner        nodes[0].owner        nodes.0.owner        (all equivalent)
    .                      the whole document
A path component that does not exist is an ERROR (exit 4), not a silent null — a query that quietly returns
nothing is how you end up "verifying" a field that was never there.

  bh json get   <file|-> <path>              print one value (scalars bare, containers as JSON)
  bh json pick  <file|-> <path> [path...]    project several paths into one JSON object (keyed by path)
  bh json keys  <file|-> [path]              the keys of an object / the indices of an array
  bh json len   <file|-> [path]              length of an object/array/string
  bh json check <file|->                     parse only — exit 0 valid, 3 malformed, 2 missing

JSONL — one JSON object PER LINE, which is what every append-only log in this system actually is
(wpt-module-adapter.receipts.jsonl, oou-transfer.jsonl, log-events.jsonl, wake.jsonl…). The single-document
verbs above cannot read those at all, so agents kept falling back to ad-hoc `python3 -c` to answer "what did
the last receipt for row X say?" (Aster.BH.JSONLQueryNerveExtension.20260714, mem37384).

  bh json lines <file|-> [--where EXPR]... [--select p[,p…]] [--tail N] [--limit N] [--last] [--count]
                                            [--lenient]

    --where p=v   p!=v   p~v (substring)   p>n   p<n   p?  (key exists)     repeatable → AND
    --select      project these paths; emits one JSON object per line (still JSONL → still pipeable)
    --tail N      only consider the last N lines (append-only logs are large; the answer is usually recent)
    --limit N     stop after N matches      --last   only the newest match      --count   just the number

FAIL-CLOSED, because a query tool that quietly returns nothing is how a false green gets written into a
receipt:
  · a malformed line is an ERROR (exit 3), not a silently-skipped record. `--lenient` skips them but REPORTS
    the count to stderr — never silently.
  · a --where path that is present in NO record at all is exit 4 (path not found), not "0 matches" — that is
    a typo in the query, not a fact about the data.
  · zero matches (on a path that does exist) is exit 1, never exit 0. `--count` is a measurement, so it
    always exits 0 and prints the number, including 0.

Exit codes:  0 ok · 1 zero matches · 2 usage / missing file · 3 malformed JSON · 4 path not found
Output is deterministic: keys sorted, UTF-8 preserved, 2-space indent — so it is safe to diff and to pipe.
"""
import json
import re
import sys

_TOKEN = re.compile(r"\[(-?\d+)\]|([^.\[\]]+)")


def parse_path(path: str) -> list:
    """'.nodes[0].owner' → ['nodes', 0, 'owner'].  '.' or '' → []."""
    p = (path or "").strip()
    if p in (".", ""):
        return []
    out: list = []
    for m in _TOKEN.finditer(p):
        idx, key = m.group(1), m.group(2)
        if idx is not None:
            out.append(int(idx))
        elif key:
            out.append(int(key) if re.fullmatch(r"-?\d+", key) else key)
    return out


def walk(doc, parts: list, path_str: str):
    cur = doc
    for i, part in enumerate(parts):
        here = path_str or "."
        if isinstance(part, int):
            if not isinstance(cur, list):
                raise KeyError(f"[{part}] — but the value at this point is {type(cur).__name__}, not a list "
                               f"(in {here}, component {i + 1})")
            if not (-len(cur) <= part < len(cur)):
                raise KeyError(f"[{part}] out of range — the list has {len(cur)} item(s) (in {here})")
            cur = cur[part]
        else:
            if not isinstance(cur, dict):
                raise KeyError(f"'{part}' — but the value at this point is {type(cur).__name__}, not an object "
                               f"(in {here}, component {i + 1})")
            if part not in cur:
                avail = ", ".join(sorted(cur)[:8]) or "(none)"
                raise KeyError(f"'{part}' not found (in {here}). Available keys: {avail}")
            cur = cur[part]
    return cur


def dump(value) -> str:
    if isinstance(value, str):
        return value                      # bare, so `$(bh json get f .a)` is directly usable in shell
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def load(src: str):
    try:
        text = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
    except OSError as e:
        print(f"ERROR: cannot read {src}: {e}", file=sys.stderr)
        sys.exit(2)
    try:
        return json.loads(text)
    except Exception as e:
        print(f"ERROR: {src} is not valid JSON: {e}", file=sys.stderr)
        sys.exit(3)


def _probe(rec, parts):
    """(found, value) — walk without raising, so a --where miss is a non-match, not a crash."""
    cur = rec
    for part in parts:
        if isinstance(part, int):
            if not isinstance(cur, list) or not (-len(cur) <= part < len(cur)):
                return False, None
            cur = cur[part]
        else:
            if not isinstance(cur, dict) or part not in cur:
                return False, None
            cur = cur[part]
    return True, cur


_OPS = ("!=", "~", ">=", "<=", "=", ">", "<")


def parse_where(expr: str):
    """'row_after.status=done' → (parts, op, value). 'x?' → (parts, '?', None)."""
    e = (expr or "").strip()
    if e.endswith("?"):
        return parse_path(e[:-1]), "?", None
    for op in _OPS:
        i = e.find(op)
        if i > 0:
            return parse_path(e[:i]), op, e[i + len(op):]
    print(f"ERROR: --where '{expr}' has no operator (use p=v, p!=v, p~v, p>n, p<n, or p? for key-exists)",
          file=sys.stderr)
    sys.exit(2)


def where_match(rec, clause) -> bool:
    parts, op, want = clause
    found, val = _probe(rec, parts)
    if op == "?":
        return found
    if not found:
        return False
    if op in (">", "<", ">=", "<="):
        try:
            a, b = float(val), float(want)
        except (TypeError, ValueError):
            return False
        return {">": a > b, "<": a < b, ">=": a >= b, "<=": a <= b}[op]
    sval = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, sort_keys=True)
    if op == "~":
        return want in sval
    return (sval == want) if op == "=" else (sval != want)


def cmd_lines(src: str, argv: list) -> int:
    wheres, select, tail, limit, last, count, lenient = [], None, 0, 0, False, False, False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--where" and i + 1 < len(argv):
            wheres.append(parse_where(argv[i + 1])); i += 2
        elif a == "--select" and i + 1 < len(argv):
            select = [p.strip() for p in argv[i + 1].split(",") if p.strip()]; i += 2
        elif a == "--tail" and i + 1 < len(argv):
            tail = int(argv[i + 1]); i += 2
        elif a == "--limit" and i + 1 < len(argv):
            limit = int(argv[i + 1]); i += 2
        elif a == "--last":
            last = True; i += 1
        elif a == "--count":
            count = True; i += 1
        elif a == "--lenient":
            lenient = True; i += 1
        else:
            print(f"ERROR: unknown option for `json lines`: {a}", file=sys.stderr)
            return 2
    try:
        raw = sys.stdin.read() if src == "-" else open(src, encoding="utf-8").read()
    except OSError as e:
        print(f"ERROR: cannot read {src}: {e}", file=sys.stderr)
        return 2

    all_lines = [ln for ln in raw.splitlines() if ln.strip()]
    scanned = all_lines[-tail:] if tail > 0 else all_lines
    records, bad = [], 0
    for n, ln in enumerate(scanned, 1):
        try:
            records.append(json.loads(ln))
        except json.JSONDecodeError as e:
            if not lenient:
                print(f"ERROR: {src} line {n} is not valid JSON: {e}. This is a JSONL query — a malformed "
                      f"record is not skipped silently (pass --lenient to skip and see the count).",
                      file=sys.stderr)
                return 3
            bad += 1
    if bad:
        print(f"⚠ --lenient: skipped {bad} malformed line(s) of {len(scanned)} scanned", file=sys.stderr)

    # A --where path that appears in NO record is a typo in the QUERY, not a fact about the data. Saying
    # "0 matches" there would be a false green — the caller would conclude the log holds no such row.
    for parts, op, _w in wheres:
        if not any(_probe(r, parts)[0] for r in records):
            shown = ".".join(str(p) for p in parts)
            print(f"ERROR: --where path '{shown}' is not present in ANY of the {len(records)} record(s) "
                  f"scanned — that is a bad path, not an empty result. (exit 4)", file=sys.stderr)
            return 4

    hits = [r for r in records if all(where_match(r, c) for c in wheres)]
    if last:
        hits = hits[-1:]
    elif limit > 0:
        hits = hits[:limit]

    if count:
        print(len(hits))
        return 0                       # a measurement: 0 is a real answer, not a failure
    if not hits:
        print(f"(0 matches in {len(records)} record(s) scanned)", file=sys.stderr)
        return 1                       # zero matches must NEVER read as success
    for r in hits:
        if select:
            out = {}
            for p in select:
                found, val = _probe(r, parse_path(p))
                out[p] = val if found else None
            print(json.dumps(out, ensure_ascii=False, sort_keys=True))
        else:
            print(json.dumps(r, ensure_ascii=False, sort_keys=True))
    return 0


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("help", "-h", "--help"):
        print((__doc__ or "").strip())
        return 0
    cmd = args[0]
    if cmd not in ("get", "pick", "keys", "len", "check", "lines") or len(args) < 2:
        print("usage: bh json {get|pick|keys|len|check|lines} <file|-> [path...]   (bh json help)",
              file=sys.stderr)
        return 2
    src = args[1]
    if cmd == "lines":
        return cmd_lines(src, args[2:])
    doc = load(src)

    if cmd == "check":
        print(f"OK: {src} is valid JSON ({type(doc).__name__})")
        return 0

    def resolve(path: str):
        try:
            return walk(doc, parse_path(path), path)
        except KeyError as e:
            print(f"ERROR: path not found — {e.args[0]}", file=sys.stderr)
            sys.exit(4)

    if cmd == "get":
        if len(args) < 3:
            print("usage: bh json get <file|-> <path>", file=sys.stderr)
            return 2
        print(dump(resolve(args[2])))
        return 0

    if cmd == "pick":
        if len(args) < 3:
            print("usage: bh json pick <file|-> <path> [path...]", file=sys.stderr)
            return 2
        out = {p: resolve(p) for p in args[2:]}
        print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    target = resolve(args[2]) if len(args) >= 3 else doc

    if cmd == "keys":
        if isinstance(target, dict):
            for k in sorted(target):
                print(k)
        elif isinstance(target, list):
            for i in range(len(target)):
                print(i)
        else:
            print(f"ERROR: {type(target).__name__} has no keys (only objects and arrays do)", file=sys.stderr)
            return 4
        return 0

    if cmd == "len":
        if isinstance(target, (dict, list, str)):
            print(len(target))
            return 0
        print(f"ERROR: {type(target).__name__} has no length", file=sys.stderr)
        return 4

    return 2


if __name__ == "__main__":
    sys.exit(main())
