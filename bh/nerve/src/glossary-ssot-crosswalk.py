#!/usr/bin/env python3
"""Compare the published BH glossary addresses (ACP SSoT vs .bh/docs/bh-terminology.md) without choosing an authority.

Union the explicit Chinese label and parenthesized Latin ID; never infer a
synonym or adjudicate different definitions. This sensor writes nothing.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import unicodedata


SOURCES = {
    "terminology": ".bh/docs/bh-terminology.md",
}
HEADING = re.compile(r"^### (.+)$", re.M)
CONCEPT = re.compile(r"^- concept_id: `[^`]+`$", re.M)
LATIN_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")


class SourceError(ValueError):
    pass


def _label(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text).strip().strip("`* ")).casefold()


def _aliases(label: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", label)
    base = re.sub(r"\s*\([^)]+\)", "", normalized).strip()
    aliases = {_label(base)}
    for token in re.findall(r"\(([^)]+)\)", normalized):
        if LATIN_ID.fullmatch(token):
            aliases.add(_label(token))
    return aliases


def _add(terms: list, label: str, definition: str, line: int) -> None:
    if not _label(label) or not definition.strip():
        raise SourceError(f"EMPTY_TERM_OR_DEFINITION:{line}")
    terms.append({"label": label.strip(), "definition": definition.strip(), "line": line})


def _table_terms(text: str, header: str) -> list:
    terms: list = []
    inside = False
    for line, raw in enumerate(text.splitlines(), 1):
        if not raw.startswith("|"):
            inside = False
            continue
        cells = [cell.strip() for cell in re.split(r"(?<!\\)\|", raw.strip("|"))]
        if len(cells) < 2:
            raise SourceError(f"INVALID_TABLE_ROW:{line}")
        if cells[0] == header:
            inside = True
            continue
        if not inside or re.fullmatch(r"[-: ]+", cells[0]):
            continue
        _add(terms, cells[0], cells[1], line)
    if not terms:
        raise SourceError("NO_TABLE_TERMS")
    return terms


def _projected_terms(text: str) -> list:
    section = text.split("\n## Terms\n", 1)
    if len(section) != 2:
        raise SourceError("NO_TERMS_SECTION")
    body = section[1].split("\n## ", 1)[0]
    matches = list(HEADING.finditer(body))
    terms: list = []
    for position, match in enumerate(matches):
        chunk = body[match.end():matches[position + 1].start() if position + 1 < len(matches) else len(body)]
        concept = CONCEPT.search(chunk)
        if concept is None:
            raise SourceError(f"MISSING_CONCEPT_ID:{match.group(1)}")
        definition = chunk[:concept.start()].strip()
        line = text[:text.index("\n## Terms\n")].count("\n") + 2 + body[:match.start()].count("\n")
        _add(terms, match.group(1), definition, line)
    if not terms:
        raise SourceError("NO_PROJECTED_TERMS")
    return terms


def scan(root: Path, accp: Path) -> dict:
    sources: dict = {}
    entries: list[tuple[str, dict, set[str]]] = []
    for name, path in {"acp": root / accp, **{key: root / relative for key, relative in SOURCES.items()}}.items():
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8")
        except (OSError, UnicodeError) as exc:
            raise SourceError(f"SOURCE_UNAVAILABLE:{path}:{exc}") from exc
        try:
            terms = _projected_terms(text) if name == "terminology" else _table_terms(text, "詞彙" if name == "acp" else "名詞")
        except SourceError as exc:
            raise SourceError(f"SOURCE_INVALID:{path}:{exc}") from exc
        sources[name] = {"path": str(path), "sha256": hashlib.sha256(raw).hexdigest(), "terms": len(terms)}
        entries.extend((name, entry, _aliases(entry["label"])) for entry in terms)

    parents = list(range(len(entries)))

    def find(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    first: dict[str, int] = {}
    for index, (_, _, aliases) in enumerate(entries):
        for alias in aliases:
            if not alias:
                raise SourceError("EMPTY_ALIAS")
            if alias in first:
                parents[find(index)] = find(first[alias])
            else:
                first[alias] = index
    groups: dict[int, list] = {}
    for index, entry in enumerate(entries):
        groups.setdefault(find(index), []).append(entry)

    rows = []
    for members in groups.values():
        definitions: dict[str, list] = {}
        aliases = set()
        for name, entry, names in members:
            definitions.setdefault(name, []).append(entry)
            aliases.update(names)
        latin = sorted(alias for alias in aliases if LATIN_ID.fullmatch(alias))
        term = latin[0] if latin else min(aliases)
        normalized = {re.sub(r"\s+", " ", entry["definition"]).strip() for _, entry, _ in members}
        state = "SINGLE_SOURCE" if len(members) == 1 else "IDENTICAL_TEXT" if len(normalized) == 1 else "DIFFERENT_TEXT"
        rows.append({"term": term, "aliases": sorted(aliases), "state": state, "definitions": definitions})
    rows.sort(key=lambda row: row["term"])
    shared = [row for row in rows if len(row["definitions"]) > 1]
    divergent = [row for row in rows if row["state"] == "DIFFERENT_TEXT"]
    duplicate_source = [row for row in rows if any(len(items) > 1 for items in row["definitions"].values())]
    return {"status": "DIVERGENT" if divergent else "NO_SHARED_TERMS" if not shared else "NO_TEXT_DIVERGENCE",
            "authority": "UNRESOLVED", "matching_rule": "union of explicit label and parenthesized Latin ID; whitespace-only definition normalization",
            "sources": sources, "union": len(rows), "shared_total": len(shared),
            "shared_divergent_total": sum(row["state"] == "DIFFERENT_TEXT" for row in shared),
            "divergent_total": len(divergent), "duplicate_source_total": len(duplicate_source), "terms": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accp", type=Path, required=True, help="selected physical BH-ACP glossary; no local fallback")
    parser.add_argument("--json", action="store_true", help="machine-readable report")
    filter_group = parser.add_mutually_exclusive_group()
    filter_group.add_argument("--only-shared", action="store_true")
    filter_group.add_argument("--only-divergent", action="store_true")
    parser.add_argument("--work-root", type=Path, default=Path(__file__).resolve().parents[3], help="Work root")
    args = parser.parse_args()
    try:
        result = scan(args.work_root, args.accp)
        if args.only_divergent:
            result["terms"] = [row for row in result["terms"] if row["state"] == "DIFFERENT_TEXT"]
        elif args.only_shared:
            result["terms"] = [row for row in result["terms"] if len(row["definitions"]) > 1]
    except SourceError as exc:
        result = {"status": "BLOCKED", "reason": str(exc), "authority": "UNRESOLVED"}
    if args.json:
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{result['status']}: " + (result.get("reason") or
              f"{result['divergent_total']} different text / {result['shared_total']} shared / {result['union']} union; authority unresolved"))
        for row in result.get("terms", []):
            print(f"{row['term']}: {row['state']}")
            if row["state"] == "DIFFERENT_TEXT":
                for source, entries in sorted(row["definitions"].items()):
                    for entry in entries:
                        print(f"  {source} ({result['sources'][source]['path']}:{entry['line']}): {entry['definition']}")
    return 2 if result["status"] == "BLOCKED" else 1 if result["status"] in ("DIVERGENT", "NO_SHARED_TERMS") else 0


if __name__ == "__main__":
    raise SystemExit(main())
