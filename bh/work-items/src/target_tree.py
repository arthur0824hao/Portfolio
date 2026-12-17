#!/usr/bin/env python3
"""Target tree 自動分組（R131L129；Arthur 2026-11-21 21:06）。

每個 Heron 的 TARGET-TREE-*.md 裡，表頭含「節點／依賴／狀態」的表就是節點表。
bh-engine 依進度把每個未完成節點算進三組，panel 直接呈現：
  self  本次 worktime 自己做：依賴都完成、且在本席上限內（跨所有 tree，依「優先」排）
  husk  快碰到的（下次、下下次 worktime）：依賴還差 1–2 層，或 ready 但超出上限 → 指定 husk
  node-a 雜事／GTH／很遠：依賴還差 ≥3 層，或 類＝雜事／GTH／遠 → 該 domain 的 Goose
已開工（狀態＝進行中／擋住且「執行」有人）的節點鎖在原執行者，不改派。

表欄：| 節點 | 內容 | 依賴 | 狀態 | 類 | 執行 | husk | 驗收 |
  狀態以 完成／進行中／等 Arthur／卡住／未開始／取消 開頭（擋住＝卡住的舊寫法）；類＝主線（預設）／Arthur／雜事／GTH／遠。
frontmatter：owner、node-a（預設＝domain Goose）、husk（預設 husk）、本輪上限（預設 3）、優先（小的先，預設 50）。

  <bh-engine venv>/bin/python -B target_tree.py show [--seat PO-Heron] [--json]
  <bh-engine venv>/bin/python -B target_tree.py check <TARGET-TREE-*.md>

R131L132：資料讀取只組裝既有 bh.remote.file.read／file.list R0 nerve。
沿既有 ~/.local/bin/bh-engine-claude-desktop-mcp authenticated relay；不啟第二個
engine、不讀憑證、不改 timer／policy。分組與 stdout 格式不變。
PO dbf754：缺 MCP SDK 或 engine 尚未連上時，僅 R0 讀取可退回本機檔案；
stderr 與 panel-hooks.jsonl 明記 NERVE_FALLBACK。已連線後的拒絕、截斷、
UNKNOWN 或讀取錯誤不得繞過；寫入類無此退路，未冒五腳本／層級全成。
"""
import argparse, asyncio, datetime, hashlib, itertools, json, os, re, sys, uuid
from pathlib import Path

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
# R131L149 六個詞：完成／進行中／等 Arthur／卡住／未開始／取消；「擋住」保留為「卡住」的舊寫法（Study-Heron 8ac009c76242 回報工具沒對齊）。
STATUS = (("完成", "done"), ("取消", "done"), ("進行中", "doing"), ("卡住", "blocked"), ("擋住", "blocked"), ("等 Arthur", "blocked"), ("等Arthur", "blocked"), ("未開始", "todo"))
FAR_KINDS = ("雜事", "GTH", "遠")
GOOSE_DOMAIN = {"PO-Heron": "PO-Goose", "Study-Heron": "Study-Goose", "Portal-Heron": "Portal-Goose",
                "TRPG-Heron": "TRPG-Goose", "School-Heron": "School-Goose-1"}
NEAR_MAX = 2
DEFAULT_CAP = 3
GROUP_NAME = {"self": "本輪自己做", "husk": "快碰到→husk", "node-a": "雜事／遠→Goose", "arthur": "Arthur"}


_EXC_GROUP = getattr(__import__("builtins"), "BaseExceptionGroup", None)  # PO-Heron r1387: node-a 系統 python 3.10 沒有 BaseExceptionGroup


def _transport_unavailable(error):
    if _EXC_GROUP is not None and isinstance(error, _EXC_GROUP):
        return all(_transport_unavailable(child) for child in error.exceptions)
    if isinstance(error, ModuleNotFoundError):
        return error.name == "mcp" or (error.name or "").startswith("mcp.")
    if isinstance(error, (OSError, TimeoutError)):
        return True
    return (type(error).__module__.startswith("mcp.")
            and getattr(getattr(error, "error", None), "code", None) in (-32000, -32001))


def _local_source_inputs(paths, *, with_registry, with_disabled):
    registry = ((WORK / "Obsidian/BH/Harness/current/REGISTRY/CURRENT-SEATS.json").read_text(
        encoding="utf-8") if with_registry else "{}")
    disabled = ((WORK / ".bh/Thread/Heron/PO-Heron/Plan/thread-stall.json").read_text(
        encoding="utf-8") if with_disabled else "{}")
    if paths is None:
        paths = (WORK / ".bh/Thread/Heron").glob("*/Plan/TARGET-TREE-*.md")
    texts = {}
    for path in sorted(Path(path) for path in paths):
        path = path if path.is_absolute() else WORK / path
        texts[path] = path.read_text(encoding="utf-8")
    return registry, disabled, texts


async def _source_inputs(paths=None, *, with_registry=True, with_disabled=True):
    availability = {"initialized": False}
    try:
        return await _nerve_source_inputs(paths, with_registry=with_registry,
                                         with_disabled=with_disabled, availability=availability)
    except Exception as error:
        if availability["initialized"] or not _transport_unavailable(error):
            raise
        reason = "MCP_SDK_MISSING" if isinstance(error, ModuleNotFoundError) else "ENGINE_UNREACHABLE"
        message = "NERVE_FALLBACK target_tree " + reason
        print(message, file=sys.stderr)
        log = WORK / ".bh/state/panel-hooks.jsonl"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"at": datetime.datetime.now().astimezone().isoformat(),
                                     "hook": "target_tree", "rc": 0, "err": message,
                                     "event": "NERVE_FALLBACK", "reason": reason,
                                     "effect_class": "R0_READ"}, ensure_ascii=False) + "\n")
        return _local_source_inputs(paths, with_registry=with_registry, with_disabled=with_disabled)


async def _nerve_source_inputs(paths=None, *, with_registry=True, with_disabled=True, availability):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client, get_default_environment

    request = "target-tree." + uuid.uuid4().hex
    sequence = itertools.count(1)
    relay = Path.home() / ".local/bin/bh-engine-claude-desktop-mcp"
    params = StdioServerParameters(command=str(relay), args=[],
                                  env={**get_default_environment(), "WORK_ROOT": str(WORK)})

    def arguments(nerve, payload):
        return {"effect": {"schema": "bh/remote-effect/v0", "request_id": request,
                           "effect_id": request + "." + str(next(sequence)),
                           "nerve_id": nerve, "provider": "claude",
                           "effect_class": "R0_READ", "no_replay": True},
                "payload": payload, "harness_policy": {}, "authority_policy": {}}

    def result(reply):
        if getattr(reply, "is_error", False) or getattr(reply, "isError", False):
            raise RuntimeError("TARGET_TREE_SENSOR_TOOL_ERROR:" + str(reply))
        blocks = [block.text for block in reply.content if getattr(block, "type", None) == "text"]
        receipt = json.loads("".join(blocks))
        if receipt.get("state") != "PASS" or receipt.get("unknown_effect"):
            raise RuntimeError("TARGET_TREE_SENSOR_REFUSED_NO_REPLAY:" +
                               json.dumps(receipt, ensure_ascii=False))
        return receipt["result"]

    async with stdio_client(params) as (reader, writer):
        async with ClientSession(reader, writer) as session:
            await session.initialize()
            availability["initialized"] = True

            async def read(path):
                reply = await session.call_tool("bh.remote.file.read",
                                               arguments("remote.file.read",
                                                         {"path": str(path), "max_bytes": 262144}))
                data = result(reply)
                raw = data["text"].encode("utf-8")
                if len(raw) != data["bytes"] or hashlib.sha256(raw).hexdigest() != data["sha256"]:
                    raise RuntimeError("TARGET_TREE_SENSOR_INCOMPLETE:" + str(path))
                return data["text"].replace("\r\n", "\n").replace("\r", "\n")

            async def listing(path):
                reply = await session.call_tool("bh.remote.file.list",
                                               arguments("remote.file.list",
                                                         {"path": str(path), "max_entries": 1000,
                                                          "recursive": False}))
                data = result(reply)
                if data["truncated"]:
                    raise RuntimeError("TARGET_TREE_SENSOR_LIST_TRUNCATED:" + str(path))
                return data["entries"]

            registry = (await read(WORK / "Obsidian/BH/Harness/current/REGISTRY/CURRENT-SEATS.json")
                        if with_registry else "{}")
            disabled = (await read(WORK / ".bh/Thread/Heron/PO-Heron/Plan/thread-stall.json")
                        if with_disabled else "{}")
            if paths is None:
                paths = []
                root = WORK / ".bh/Thread/Heron"
                for seat in await listing(root):
                    if seat["kind"] != "directory":
                        continue
                    seat_root = root / seat["name"]
                    if not any(item["name"] == "Plan" and item["kind"] == "directory"
                               for item in await listing(seat_root)):
                        continue
                    for item in await listing(seat_root / "Plan"):
                        name = item["name"]
                        if item["kind"] == "file" and name.startswith("TARGET-TREE-") and name.endswith(".md"):
                            paths.append(seat_root / "Plan" / name)
            texts = {}
            for path in sorted(Path(path) for path in paths):
                path = path if path.is_absolute() else WORK / path
                texts[path] = await read(path)
            return registry, disabled, texts


def _registry(text):
    try:
        reg = json.loads(text)
    except (ValueError, TypeError):
        reg = {}
    out = {}
    for kind in ("Heron", "Goose", "Agent", "Finch"):
        v = reg.get(kind) or []
        for n in (v.keys() if isinstance(v, dict) else v):
            name = n if isinstance(n, str) else (n.get("id") or n.get("seat"))
            if name:
                out[name] = kind
    return out


def _disabled(text):
    try:
        st = json.loads(text)
    except (ValueError, TypeError):
        return set()
    d = st.get("disable") or {}
    return set(d.keys() if isinstance(d, dict) else d)


def _frontmatter(text):
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text
    fm = {}
    for line in text[4:end].splitlines():
        m = re.match(r"([^:#\s][^:]*):\s*(.*)$", line)
        if m:
            fm[m.group(1).strip()] = m.group(2).strip().strip('"')
    return fm, text[end + 4:]


def _cells(line):
    s = line.strip()
    if not s.startswith("|"):
        return None
    s = s[1:-1] if s.endswith("|") and len(s) > 1 else s[1:]
    return [c.strip() for c in re.split(r"(?<!\\)\|", s)]


def _seat_in(text, reg):
    """First registered seat name appearing in free text (e.g. 'Woodpecker（Owl 代）＋Raven')."""
    best = None
    for name in reg:
        i = text.find(name)
        if i >= 0 and (best is None or i < best[0] or (i == best[0] and len(name) > len(best[1]))):
            best = (i, name)
    if best:
        return best[1]
    return "Arthur" if "Arthur" in text else (text.strip() or None)


def parse(path, reg=None):
    registry, _, texts = asyncio.run(_source_inputs([path], with_registry=reg is None,
                                                  with_disabled=False))
    path, text = next(iter(texts.items()))
    return _parse_text(path, text, reg if reg is not None else _registry(registry))


def _parse_text(path, text, reg):
    path = Path(path)
    fm, body = _frontmatter(text)
    owner = fm.get("owner") or path.parent.parent.name
    try:
        cap = int(fm.get("本輪上限") or DEFAULT_CAP)
    except ValueError:
        cap = DEFAULT_CAP
    try:
        prio = int(fm.get("優先") or 50)
    except ValueError:
        prio = 50
    tree = {"file": str(path.relative_to(WORK)) if str(path).startswith(str(WORK)) else str(path),
            "name": path.stem.replace("TARGET-TREE-", ""), "owner": owner,
            "node-a": fm.get("node-a") or GOOSE_DOMAIN.get(owner) or owner.replace("-Heron", "-Goose"),
            "husk": fm.get("husk") or "", "cap": cap, "prio": prio, "nodes": [], "errors": []}
    lines = body.splitlines()
    i = 0
    while i < len(lines):
        head = _cells(lines[i])
        sep = _cells(lines[i + 1]) if i + 1 < len(lines) else None
        if head and sep and all(re.fullmatch(r":?-{3,}:?", c) for c in sep) and {"節點", "依賴", "狀態"} <= set(head):
            idx = {k: n for n, k in enumerate(head)}
            i += 2
            while i < len(lines):
                row = _cells(lines[i])
                if row is None:
                    break
                get = lambda k: row[idx[k]] if k in idx and idx[k] < len(row) else ""
                nid = get("節點").strip("* ")
                raw = get("狀態").lstrip("* ")
                status = next((v for k, v in STATUS if raw.startswith(k)), None)
                if status is None:
                    tree["errors"].append(f"{nid}：狀態要以 完成／進行中／等 Arthur／卡住／未開始／取消 開頭（現在：{raw[:20]}）")
                    status = "todo"
                deps = [d.strip("* ") for d in re.split(r"[,，、;；\s]+", get("依賴")) if d.strip("* ") and d.strip() not in ("—", "-", "無")]
                kind = get("類") or "主線"
                doer_txt = get("執行")
                doer = _seat_in(doer_txt, reg) if doer_txt and doer_txt not in ("—", "-") else None
                if status in ("doing", "blocked") and not doer:
                    doer = owner
                tree["nodes"].append({"id": nid, "title": re.sub(r"\s+", " ", get("內容"))[:90], "deps": deps,
                                      "status": status, "status_raw": raw[:100], "kind": kind,
                                      "doer": doer, "husk": _seat_in(get("husk"), reg) if get("husk") and get("husk") not in ("—", "-") else ""})
                i += 1
            continue
        i += 1
    if not tree["nodes"]:
        tree["errors"].append("沒有節點表：表頭要含 節點、依賴、狀態")
    ids = [n["id"] for n in tree["nodes"]]
    for dup in sorted({x for x in ids if ids.count(x) > 1}):
        tree["errors"].append(f"節點編號重複：{dup}")
    return tree


def _depths(tree):
    by = {n["id"]: n for n in tree["nodes"]}
    memo = {}

    def d(nid, stack):
        if nid in memo:
            return memo[nid]
        n = by.get(nid)
        if n is None:
            tree["errors"].append(f"依賴 {nid} 不在本樹")
            return 0
        if n["status"] == "done":
            memo[nid] = -1
            return -1
        if nid in stack:
            tree["errors"].append(f"循環依賴：{'→'.join(stack + (nid,))}")
            return 0
        v = 0
        for dep in n["deps"]:
            x = d(dep, stack + (nid,))
            if x >= 0:
                v = max(v, x + 1)
        if n["status"] == "blocked":
            v = max(v, 1)
        memo[nid] = v
        return v

    for n in tree["nodes"]:
        n["depth"] = d(n["id"], ())


def _role(who, owner, reg):
    if who == owner:
        return "self"
    if who == "Arthur":
        return "arthur"
    k = reg.get(who)
    return {"Goose": "node-a", "Agent": "husk", "Heron": "self" if who == owner else "husk"}.get(k, "husk")


def compute(trees=None):
    return _load_and_compute(trees=trees)


def _load_and_compute(paths=None, trees=None):
    registry, disabled_text, texts = asyncio.run(_source_inputs(paths if trees is None else []))
    reg = _registry(registry)
    disabled = _disabled(disabled_text)
    if trees is None:
        trees = [_parse_text(path, text, reg) for path, text in texts.items()]
    for t in trees:
        _depths(t)
    used = {}
    # 1) locked: already started nodes stay with their doer.
    for t in sorted(trees, key=lambda t: (t["prio"], t["name"])):
        for n in t["nodes"]:
            n["flags"] = []
            if n["status"] == "done":
                n["group"], n["who"] = "done", n["doer"]
                continue
            if n["status"] in ("doing", "blocked") and n["doer"]:
                n["who"], n["locked"] = n["doer"], True
                n["group"] = _role(n["who"], t["owner"], reg)
                if n["group"] == "self":
                    used[t["owner"]] = used.get(t["owner"], 0) + 1
    # 2) the rest, in priority / table order.
    for t in sorted(trees, key=lambda t: (t["prio"], t["name"])):
        cap = t["cap"]
        for n in t["nodes"]:
            if n["status"] == "done" or n.get("locked"):
                continue
            if n["kind"].startswith("Arthur"):
                n["group"], n["who"] = "arthur", "Arthur"
            elif any(n["kind"].startswith(k) for k in FAR_KINDS):
                n["group"], n["who"] = "node-a", t["node-a"]
            elif n["depth"] == 0 and used.get(t["owner"], 0) < cap:
                n["group"], n["who"] = "self", t["owner"]
                used[t["owner"]] = used.get(t["owner"], 0) + 1
            elif n["depth"] <= NEAR_MAX:
                n["group"] = "husk"
                n["who"] = n["husk"] or t["husk"] or "未指定husk"
                if n["depth"] == 0:
                    n["flags"].append("ready 但超出本輪上限")
            else:
                n["group"], n["who"] = "node-a", t["node-a"]
            if n["group"] == "husk" and n["who"] in disabled:
                n["flags"].append(f"{n['who']} 失能，要改指定 husk")
            if n["who"] == "未指定husk":
                n["flags"].append("沒指定 husk")
    return trees


def _item(t, n):
    return {"tree": t["name"], "file": t["file"], "owner": t["owner"], "id": n["id"], "title": n["title"],
            "status": n["status"], "status_raw": n["status_raw"], "depth": n.get("depth"), "group": n.get("group"),
            "who": n.get("who"), "locked": bool(n.get("locked")), "flags": n.get("flags", [])}


def for_seat(seat, trees=None):
    trees = compute(trees)
    own = {g: [] for g in GROUP_NAME}
    assigned, errors = [], []
    for t in trees:
        for e in t["errors"]:
            if t["owner"] == seat:
                errors.append(f"{t['name']}：{e}")
        for n in t["nodes"]:
            if n.get("group") in (None, "done"):
                continue
            it = _item(t, n)
            if t["owner"] == seat:
                own[n["group"]].append(it)
            if n.get("who") == seat and t["owner"] != seat:
                assigned.append(it)
    counts = {g: len(v) for g, v in own.items()}
    counts["assigned"] = len(assigned)
    return {"own": own, "assigned": assigned, "errors": errors, "counts": counts,
            "trees": [t["name"] for t in trees if t["owner"] == seat]}


def print_panel(seat, r):
    for e in r["errors"]:
        print("TARGET_TREE_ERROR", e)
    if r["trees"]:
        print("TARGET_TREE_COUNTS", json.dumps(r["counts"], ensure_ascii=False), "（本席 tree：" + "、".join(r["trees"]) + "）")
    for g in ("self", "husk", "node-a", "arthur"):
        for it in r["own"][g]:
            tag = {"self": "TARGET_TREE_SELF", "husk": "TARGET_TREE_HUSK", "node-a": "TARGET_TREE_GOOSE", "arthur": "TARGET_TREE_ARTHUR"}[g]
            extra = ("　⚠" + "；".join(it["flags"])) if it["flags"] else ""
            print(tag, f"{it['tree']}/{it['id']}", "→", it["who"], "｜", it["title"][:60], f"（{it['status_raw'][:30]}）" + extra)
    for it in r["assigned"]:
        print("TARGET_TREE_ASSIGNED", f"{it['owner']}:{it['tree']}/{it['id']}", f"[{GROUP_NAME.get(it['group'])}]",
              "｜", it["title"][:60], f"（{it['status_raw'][:30]}；{it['file']}）")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show"); s.add_argument("--seat"); s.add_argument("--json", action="store_true")
    c = sub.add_parser("check"); c.add_argument("file")
    a = ap.parse_args()
    if a.cmd == "check":
        t = _load_and_compute(paths=[a.file])[0]
        for e in t["errors"]:
            print("ERROR", e)
        for n in t["nodes"]:
            print(n["id"], n["status"], "depth", n["depth"], "→", n.get("group"), n.get("who"), *n.get("flags", []))
        return 1 if t["errors"] else 0
    if a.seat:
        r = for_seat(a.seat)
        print(json.dumps(r, ensure_ascii=False, indent=1)) if a.json else print_panel(a.seat, r)
        return 0
    trees = compute()
    if a.json:
        print(json.dumps([{**{k: v for k, v in t.items() if k != "nodes"}, "nodes": [_item(t, n) for n in t["nodes"]]} for t in trees], ensure_ascii=False, indent=1))
    else:
        for t in trees:
            for n in t["nodes"]:
                print(t["owner"], t["name"], n["id"], n["status"], n.get("depth"), n.get("group"), n.get("who"), *n.get("flags", []))
    return 0


if __name__ == "__main__":
    sys.exit(main())
