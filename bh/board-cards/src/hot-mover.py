#!/usr/bin/env python3
"""hot 卡隨欄位自動進出（Arthur 2026-11-21 21:41 WB「標了processed可以自動移出hot嗎」）。

Obsidian.Main:human/hot/ 只放輪到 Arthur 的卡：
  hot 裡 欄＝Processed／Issue&&Agenda（輪到寫的席位） → 移到 scrumban/processing/
  processing 裡 欄＝Ready／Active（又輪到 Arthur）     → 移回 human/hot/
Accepted 照 R131L127 由寫的席位代謝，不在這裡搬。worktime 兩個資料夾都讀，席位照樣收得到卡。
只有 EDIT-NODE.json 明確指定的編輯機可離線搬卡。心跳僅供觀察，換機要先確認舊編輯機已停寫。
    python3 hot-mover.py [--dry-run]
"""
import json, os, re, socket, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))
sys.path.insert(0, str(Path(__file__).resolve().parent))  # hot_place 在本資料夾；被測試以 importlib 載入時也找得到
from temp_relocation import rename_noreplace
import todelete_root as todelete  # noqa: E402  R131L194：_to_delete 只在 Work/ 下
from hot_place import place, hot_dirs, SUBDIRS  # noqa: E402  p1209 hot 分 卷／card／slides

WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
HUMAN = Path(os.environ.get("OBSIDIAN_MAIN_VAULT") or WORK / "Obsidian/Main") / "human"
HOT, PROC = HUMAN / "hot", HUMAN.parent / "scrumban" / "processing"  # Arthur 11-26 16:50 WB「human下只留 hot 跟 cold」（PO-Heron r1565）
OUT_LANES = {"Processed", "Issue&&Agenda", "I&A", "Arthur 已回"}
BACK_LANES = {"Ready", "Active"}
# Arthur 2026-11-23 15:20 WB「啊accpted怎麼沒人收」（PO-Heron r1475）：欄＝Accepted 的卡自動收到 scrumban/accepted/。
ACC_LANES = {"Accepted"}
ACC_DIR = HUMAN.parent / "scrumban" / "accepted"
LOG = WORK / ".bh/state/hot-mover.jsonl"


def lane(p):
    try:
        t = p.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    if not t.startswith("---\n"):
        return None
    m = re.search(r'^欄:\s*"?([^"\n]*?)"?\s*$', t[4:t.find("\n---", 4)], re.M)
    return m.group(1).strip() if m else None


def move(src, dst_dir, dry):
    dst = dst_dir / src.name
    if dst.exists():
        return {"skip": src.name, "reason": "目的地已有同名檔"}
    if not dry:
        dst_dir.mkdir(parents=True, exist_ok=True)
        os.rename(src, dst)
    return {"moved": src.name, "from": src.parent.name, "to": dst_dir.name}


CONFLICT = re.compile(r"\.sync-conflict-\d{8}-\d{6}-[A-Z0-9]{7}")
TRASH = todelete.stage_of(HUMAN.parent, WORK) / "sync-conflict-auto"  # R131L194


def _other(t):
    """frontmatter 其他 欄位（Arthur 留言）的文字行。"""
    end = t.find("\n---", 4) if t.startswith("---\n") else -1
    fm = t[4:end] if end > 0 else ""
    m = re.search(r'^其他:(.*?)(?=^\S[^\n]*:|\Z)', fm, re.M | re.S)
    if not m:
        return []
    return [x.strip().strip('"|').strip() for x in m.group(1).splitlines() if x.strip().strip('"|').strip()]


def _arthur_fields(t):
    """r1656d（PR-PO-Heron-407）：Arthur 會寫的欄位＝「其他」「選擇」＋卡上 meta-bind 輸入框綁定的欄位根（INPUT[...:討論.x] → 討論）。
    回傳 {欄位: 值}，只收有值的；讀不懂 frontmatter 就退回只看「其他」。"""
    end = t.find("\n---", 4) if t.startswith("---\n") else -1
    if t.startswith("---\n") and end < 0:
        return None  # r1658（PO-Goose e5b11e9e95ae）：frontmatter 開了沒關＝截斷，無法核對
    _bind = re.findall(r"INPUT\[[^\]\n]*?:([^\]\s:]+)\]", t)
    keys = {"其他", "選擇", "作答", "討論", "留言", "Arthur留言", "附件", "標註", "段落問題"} | {k.split(".")[0] for k in _bind}
    try:
        import yaml
        fm = yaml.safe_load(t[4:end]) if end > 0 else {}
        if fm is not None and not isinstance(fm, dict):
            return None  # r1659（PO-Goose 54613bb1a291）：根不是 mapping（例如 sequence）＝無法核對
        fm = fm if isinstance(fm, dict) else {}
    except Exception:
        return None  # r1657（PO-Goose 4de2038f9c5b）：讀不懂＝無法判定，呼叫端要留原處，不能當成沒有留言
    for _b in _bind:  # r1658：綁 a.b 但 a 有值卻不是 dict＝資料根形狀不符，無法核對
        _parts = _b.split(".")
        _v = fm
        for _p in _parts[:-1]:
            _v = _v.get(_p) if isinstance(_v, dict) else _v
            if _v is not None and not isinstance(_v, dict):
                return None
    out = {}
    for k in keys:
        v = fm.get(k)
        if v not in (None, "", [], {}):
            out[k] = v
    return out


def _stage_hot_file(src, dst, dry):
    if src.is_symlink():
        return "來源是符號連結，留原處"
    if os.path.lexists(dst):
        return "隔離區已存在同名項目，兩份均保留"
    if dry:
        return None
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Work/Obsidian can pass through a known top-level symlink. Pass
        # physical parent paths to the existing pinned no-replace primitive.
        source = src.parent.resolve(strict=True) / src.name
        destination = dst.parent.resolve(strict=True) / dst.name
        rename_noreplace(source, destination)
    except FileExistsError:
        return "隔離區已存在同名項目，兩份均保留"
    except (OSError, ValueError, AttributeError) as exc:
        return f"移入隔離區未完成，待核對：{type(exc).__name__}"
    return None


def conflicts(dry):
    """Syncthing 衝突副本（R131L131 維運自動化；School-Heron／Study-Heron 11-22 回報）：
    副本比正本舊、而且副本的 Arthur 留言全都已在正本裡 → 移到 Main 對應的 Work/_to_delete 來源分組/sync-conflict-auto/<日>/（不刪）；
    否則留在原地、記 review，交寫卡席位看。"""
    rows = []
    for d in (*hot_dirs(HOT), PROC):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.md")):
            if not CONFLICT.search(p.name):
                continue
            stem = CONFLICT.sub("", p.name)
            orig = next((q for q in (*(h / stem for h in hot_dirs(HOT)), PROC / stem) if q.is_file()), None)
            row = {"conflict": p.name, "from": d.name}
            try:
                ct = p.read_text(encoding="utf-8")
                ot = orig.read_text(encoding="utf-8") if orig else ""
            except (OSError, UnicodeError) as e:
                rows.append(dict(row, review=f"讀不到：{type(e).__name__}")); continue
            if not orig:
                rows.append(dict(row, review="找不到正本")); continue
            older = p.stat().st_mtime <= orig.stat().st_mtime
            missing = [x for x in _other(ct) if x not in ot]
            _of = _arthur_fields(ot); _cf = _arthur_fields(ct)
            if _of is None or _cf is None:  # r1657：任一邊 frontmatter 讀不懂就不搬，記 review 交寫卡席位
                rows.append(dict(row, review="frontmatter 讀不懂（" + ("副本" if _cf is None else "正本") + "），無法核對 Arthur 欄位，留原處")); continue
            missing += [k for k, v in _cf.items() if _of.get(k) != v and k != "其他"]  # r1656d：選擇與輸入框欄位也比
            if older and not missing:
                dst = TRASH / __import__("time").strftime("%Y%m%d") / d.name
                reason = _stage_hot_file(p, dst / p.name, dry)
                if reason:
                    rows.append(dict(row, review=reason))
                    continue
                rows.append(dict(row, moved_to=str(dst)))
            else:
                rows.append(dict(row, review=("副本比正本新" if not older else "副本有正本沒有的 Arthur 留言"), missing=missing[:3]))
    return rows


STUB_MARK = "bh-hot-stub"
SCRUMBAN = HUMAN.parent / "scrumban" / "cards"
STUB_TRASH = todelete.stage_of(HUMAN.parent, WORK) / "hot-stubs"


def _fm_field(t, key):
    end = t.find("\n---", 4) if t.startswith("---\n") else -1
    m = re.search(r'^' + key + r':\s*"?([^"\n]*?)"?\s*$', t[4:end], re.M) if end > 0 else None
    return m.group(1).strip() if m else ""


def _stub_content(name):
    return f"%% {STUB_MARK}: scrumban/cards/{name} %%\n![[scrumban/cards/{Path(name).stem}]]\n"


def mirror_scrumban(dry):
    """Arthur 2026-11-23 15:11 WB「human/hot下要有active跟ready啊」（PO-Heron r1474）：
    Humanban 的卡（scrumban/cards，跟 Notion 同步，不能搬）只要 類＝Human、欄＝Ready／Active，
    就在 hot 放一張「↗ 卡名」入口，內容嵌入原卡；原卡離開 Ready／Active，入口移到 Main 對應的 Work/_to_delete 來源分組/hot-stubs/。"""
    rows, want = [], {}
    if SCRUMBAN.is_dir():
        for c in sorted(SCRUMBAN.glob("*.md")):
            try:
                t = c.read_text(encoding="utf-8")[:6000]
            except (OSError, UnicodeError):
                continue
            if _fm_field(t, "類") == "Human" and _fm_field(t, "欄") in BACK_LANES:
                want["↗ " + c.name] = c
    for name, c in want.items():
        dst = HOT / "card" / name
        body = _stub_content(c.name)
        if os.path.lexists(dst):
            try:
                if not dst.is_symlink() and dst.read_text(encoding="utf-8") == body:
                    continue
            except (OSError, UnicodeError):
                pass
            rows.append({"stub_review": name, "reason": "已有同名內容，保留原件"})
            continue
        if not dry:
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                with dst.open("x", encoding="utf-8") as stream:
                    stream.write(body)
            except FileExistsError:
                rows.append({"stub_review": name, "reason": "已有同名內容，保留原件"})
                continue
        rows.append({"stub": name, "for": "scrumban/cards/" + c.name})
    for d in (*hot_dirs(HOT), PROC):
        for p in sorted(d.glob("↗ *.md")) if d.is_dir() else []:
            if p.name in want and d == HOT / "card":
                continue
            try:
                if p.is_symlink():
                    continue
                body = p.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if body != _stub_content(p.name.removeprefix("↗ ")):
                if STUB_MARK in body[:300]:
                    rows.append({"stub_review": p.name, "reason": "舊標記或已編修入口，保留原件"})
                continue
            to = STUB_TRASH / time.strftime("%Y%m%d")
            reason = _stage_hot_file(p, to / p.name, dry)
            if reason:
                rows.append({"stub_review": p.name, "reason": reason})
                continue
            rows.append({"stub_retired": p.name, "to": str(to)})
    return rows


COLD = WORK / ".bh/Metabolism/cold/files/hot"


def metabolize(dry):
    """R131L127(4)＋R131L83：欄＝Accepted 的 Human 卡由寫的席位代謝——原件進 .bh/Metabolism/cold/files/hot/<writer>/、
    INDEX.jsonl 記 sha256 與理由，再從看板拿掉。Arthur 2026-11-23 15:30「accepted的規則是什麼? 我問你為什麼沒收」：
    node-a 每分鐘代各席自動做（PO-Heron r1476）。範圍：human/hot、scrumban/processing、scrumban/accepted（舊誤收區）、
    scrumban/cards 裡 類＝Human 的卡。"""
    import hashlib, shutil
    rows = []
    srcs = []
    for d in (*hot_dirs(HOT), PROC, ACC_DIR):
        srcs += [p for p in sorted(d.glob("*.md")) if d.is_dir()]
    if SCRUMBAN.is_dir():
        srcs += sorted(SCRUMBAN.glob("*.md"))
    for p in srcs:
        if p.name.startswith(".") or CONFLICT.search(p.name):
            continue
        try:
            t = p.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if p.parent == HOT / "slides" or place(p, t) == "slides":
            continue  # WB owns slide lanes, including legacy files.
        if _fm_field(t, "欄") != "Accepted":
            continue
        if str(_fm_field(t, "常駐") or "").strip().strip('"').lower() in ("true", "是", "yes"):
            continue  # PO-Heron r1682（Arthur 2026-12-06 00:42「你在所有卷的基礎metadata加一個常駐的開關」；其他卷種除非標明，不常駐、跑完就代謝）：取代原本 kind＝discuss 一律不代謝
        if p.parent == SCRUMBAN and _fm_field(t, "類") != "Human":
            continue
        writer = re.sub(r"[^\w.-]", "", _fm_field(t, "writer")) or "unknown"
        data = p.read_bytes(); sha = hashlib.sha256(data).hexdigest()
        dst = COLD / writer / p.name
        if dst.exists() and hashlib.sha256(dst.read_bytes()).hexdigest() != sha:
            dst = dst.with_name(dst.stem + "-" + sha[:8] + dst.suffix)
        rel = str(p.relative_to(HUMAN.parent))
        row = {"hot_path": "Obsidian.Main:" + rel, "cold_path": ".bh/Metabolism/cold/files/hot/" + writer + "/" + dst.name,
               "bytes": len(data), "sha256": sha, "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
               "reason": "欄＝Accepted，hot-mover 自動代謝（Arthur 11-23 15:30）", "rule": "R131L127(4)、R131L83"}
        if not dry:
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.copy2(p, dst)
            if hashlib.sha256(dst.read_bytes()).hexdigest() != sha:
                rows.append({"metabolize_skip": p.name, "reason": "冷存副本比對不符"}); continue
            with open(COLD / writer / "INDEX.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            # Arthur 2026-12-02 19:21 WB「改成一律開新卡 雙鏈舊卡 或用![[]]內嵌」（PO-Heron r1651）：舊卡要能被 [[ ]] 連到，
            # 收 Accepted 後留在 Obsidian 庫內的 scrumban/archive/<writer>/（Humanban 不顯示），不再從庫裡移除；冷存副本與 INDEX 照舊。
            arch = HUMAN.parent / "scrumban" / "archive" / writer / p.name
            if arch.exists() and hashlib.sha256(arch.read_bytes()).hexdigest() != sha:
                arch = arch.with_name(arch.stem + "-" + sha[:8] + arch.suffix)
            arch.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(arch))
        rows.append({"metabolized": rel, "to": row["cold_path"], "archived_in_vault": "scrumban/archive/" + writer + "/" + p.name})
    return rows


# PRR-PO-Finch-6（Arthur 2026-12-07 10:42「為什麼human/cold下出現不該出現的東西」）：human/cold 只放自動產生的檢視與總結卷；
# 卡片照欄位歸位（Ready／Active→hot，Processed／I&A／Accepted→scrumban/processing，Accepted 下一輪由 metabolize 代謝）。
# 白名單外又沒有欄的檔不自動搬，記 cold_alert 給 panel 與寫卡席。
COLD_H = HUMAN / "cold"
COLD_ALLOW = {"cold.md", "EP.md", "Humanban.md", "Panel.md", "WorktimeFlow.md", "學習計畫.md",
              "panels", "席位工作台", "tracker", ".space", "二推備審-116臺大"}


def cold_guard(dry):
    rows = []
    if not COLD_H.is_dir():
        return rows
    for p in sorted(COLD_H.iterdir()):
        # Named cold shelves. Continue reporting files masquerading as directories.
        if p.name in {"slides","卷"} and p.is_dir() and not p.is_symlink():
            continue
        if p.name in COLD_ALLOW or CONFLICT.search(p.name):
            continue
        ln = lane(p) if p.is_file() and p.suffix == ".md" else None
        if ln in BACK_LANES:
            r = move(p, HOT / place(p), dry)
        elif ln in OUT_LANES or ln in ACC_LANES:
            r = move(p, PROC, dry)
        else:
            rows.append({"cold_alert": p.name, "reason": "human/cold 白名單外、沒有欄，不自動搬；寫卡席歸位或代謝（PRR-PO-Finch-6）"})
            continue
        r["cold_guard"] = ln
        rows.append(r)
    return rows


def _answer_tail(text, template):
    """Only narrow the newly generated control for an explicit FYI result card."""
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        return template
    head, body = text[4:].split("\n---\n", 1)
    try:
        import yaml
        fm = yaml.safe_load(head)
        node = yaml.compose(head, Loader=yaml.SafeLoader)
        if not isinstance(fm, dict) or len(node.value) != len(fm) or any(k.value == "<<" for k, _ in node.value):
            return template
    except Exception:
        return template
    if (fm.get("分類") != "result" or fm.get("類") != "Human" or
            fm.get("常駐", False) is not False or "kind" in fm or "卷種" in fm or
            fm.get("選擇", []) not in ([], ["LGTM"]) or
            any(re.search(r"選項|選單|題目|作答|決策|choices?|options?|^回報[.．]", str(k), re.I) for k in fm)):
        return template
    visible = re.split(r"(?m)^## (?:歷史|先前)(?:[ \t].*)?$", body, 1)[0]
    # The first substantive line must opt in. Do not infer a policy from missing copy.
    first = next((x.strip() for x in visible.splitlines() if x.strip() and not x.startswith("# ")
                  and not re.fullmatch(r"## 最新(?:（[^）]*）)?", x.strip())), "")
    if first not in ("要你做：無（純知會）", "要你做：無（純知會）。", "Arthur 不用動手。", "Arthur 不用動手（純知會）。"):
        return template
    if re.search(r"[?？]|INPUT\[|選項|請選|請答|要選|回答下列|是[／/或、]否|是[：:]|否[：:]|"
                 r"請(?:你|您| Arthur)|要你做[：:](?!無（純知會）)|請回|請勾|選擇|方案|是否|核可|同意|拒絕|[甲乙丙丁①②③④][、:：.]|"
                 r"(?<![A-Za-z0-9])[A-D](?![A-Za-z0-9])|選擇題|決定|核准|放行|二選一", visible, re.I):
        return template
    old = "INPUT[multiSelect(option(LGTM), option(是), option(否), option(A), option(B), option(C), option(D)):選擇]"
    if template.splitlines().count(old) != 1:
        return template
    return template.replace(old, "INPUT[multiSelect(option(LGTM)):選擇]", 1)


def ensure_answer_block(dry):
    """Arthur 2026-11-22 16:07「action卡下面該有的也要有阿」：hot／processing 的卡缺範本下半段（狀態按鈕、回答欄、目前表）就自動補上（PO-Heron r1406）。"""
    tpl = next((d / "Humanban 卡（hot 同用）.md" for d in (HOT.parent.parent / "模板", HOT.parent.parent / "模板") if (d / "Humanban 卡（hot 同用）.md").exists()), HOT.parent.parent / "模板" / "Humanban 卡（hot 同用）.md")
    try:
        lines = tpl.read_text(encoding="utf-8").splitlines()
        i0 = next(i for i, l in enumerate(lines) if l.startswith(("## 回答", "## 狀態")))
        i1 = next((i for i, l in enumerate(lines) if i > i0 and l.startswith("## 歷史")), len(lines))  # r1656：不把範本的「## 歷史」也接進卡（PO-Goose 1f20ee6e93e2）
        tail = "\n".join(lines[i0:i1]).rstrip() + "\n"
        _c0 = next((i for i, l in enumerate(lines) if l.startswith("## 目前") and i < i0), None)  # r1656：卡沒有「## 目前」時一起補（四段完整）
        tail_cur = ("\n".join(lines[_c0:i0]).rstrip() + "\n\n") if _c0 is not None else "## 目前\n\n沒有。\n\n"
    except Exception:
        return []
    rows = []
    # p1209：slides/ 是投影片，不加回答區（核心 Slides 顯示不出 meta-bind，School-Heron 12-09）
    for d in (*(h for h in hot_dirs(HOT) if h.name != "slides"), PROC):
        for p in sorted(d.glob("*.md")) if d.is_dir() else []:
            if p.name.startswith(".") or CONFLICT.search(p.name):
                continue
            # PO-Heron r1563：School-Heron cd73ca497dd2 回報 Arthur 按 Processed 後卡片內文被洗成只剩範本下半段。
            # 疑似本函式在 Obsidian 寫檔途中讀到半個檔再整檔寫回（競態）。改成：剛動過 15 秒內不碰、讀寫之間檔案有變不碰、
            # 內文（frontmatter 之後）幾乎是空的不碰，寫入用暫存檔＋os.replace。
            try:
                st0 = p.stat()
            except OSError:
                continue
            if time.time() - st0.st_mtime < 15:
                continue
            t = p.read_text(encoding="utf-8")
            if "meta-bind-button" in t or "BUTTON[scrumban-status" in t or STUB_MARK in t[:300]:
                continue
            _end = t.find("\n---", 4) if t.startswith("---\n") else -1
            if len(t[_end + 4:].strip()) < 200 if _end > 0 else len(t.strip()) < 200:
                rows.append({"answer_block_skipped_near_empty": p.name, "dir": d.name})
                continue
            if not dry:
                st1 = p.stat()
                if (st1.st_mtime, st1.st_size) != (st0.st_mtime, st0.st_size):
                    continue
                _tmp = p.with_name("." + p.name + ".hm-tmp")
                _mh = re.search(r"(?m)^## (歷史|先前)", t)
                card_tail = _answer_tail(t, tail) if d.name != "卷" and "卷｜" not in p.name else tail
                _tail = (tail_cur if not re.search(r"(?m)^## 目前", t) else "") + card_tail  # 每張卡各算，不累加
                _new = (t[:_mh.start()].rstrip() + "\n\n" + _tail + "\n" + t[_mh.start():]) if _mh else (t.rstrip() + "\n\n" + _tail + "\n## 歷史\n\n沒有。\n")
                _ma = re.search(r"(?m)^## (回答|狀態)[ \t]*$", t)
                if _ma:  # r1656c（PO-Goose d52e8dbab0d6）：卡已有回答段（只有人寫的字、沒有控制）→ 控制併進原回答段，不另開第二個回答，人寫的字原樣留著
                    _ctrl = card_tail.split("\n", 1)[1] if "\n" in card_tail else ""
                    if re.search(r"(?m)^### 你的回答與狀態", t):
                        _ctrl = _ctrl.split("### 你的回答與狀態")[0]
                    _pre = t[:_ma.start()]
                    if not re.search(r"(?m)^## 目前", t):
                        _pre = _pre.rstrip() + "\n\n" + tail_cur
                    _new = _pre + t[_ma.start():_ma.end()] + "\n\n" + _ctrl.strip("\n") + "\n" + t[_ma.end():]
                    if not re.search(r"(?m)^## (歷史|先前)", _new):
                        _new = _new.rstrip() + "\n\n## 歷史\n\n沒有。\n"
                _tmp.write_text(_new, encoding="utf-8")
                os.replace(_tmp, p)
            rows.append({"answer_block_added": p.name, "dir": d.name})
    return rows



AUTO_ACCEPT_H = 24   # PO-Heron r1703（P&R-PO-Heron-436）：Processed 沒寫字超過 24 小時由機器代收
BACKLOG_H = 6
BACKLOG_OUT = WORK / "Obsidian/BH/agent/hot-mover/processed-backlog.json"
_TPL = HUMAN.parent / "模板" / "Humanban 卡（hot 同用）.md"


def _arthur_marks(t):
    """L231：段落問題框、%%／== 標註也算 Arthur 寫字；模板本來就有的不算。"""
    try:
        tpl = _TPL.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        tpl = ""
    body = t[t.find("\n---", 4) + 4:] if t.startswith("---\n") else t
    ann = [a.strip() for a in re.findall(r"%%(.+?)%%", body, re.S) if a.strip() and a not in tpl]
    hl = [h for h in re.findall(r"==([^=\n]{2,})==", body) if h not in tpl]
    return ann + hl


def _append_review_stamp(frontmatter, stamp):
    """Append one review while preserving all previous YAML values and text."""
    try:
        import yaml
        from yaml.nodes import MappingNode, ScalarNode, SequenceNode

        document = yaml.compose(frontmatter)
        before = yaml.safe_load(frontmatter)
        if not isinstance(document, MappingNode) or not isinstance(before, dict):
            return None
        matches = [v for k, v in document.value if isinstance(k, ScalarNode) and k.value == "已審核"]
        if len(matches) > 1:
            return None
        history = before.get("已審核")
        encoded = json.dumps(stamp, ensure_ascii=False)
        if not matches:
            updated = frontmatter + "\n已審核:\n  - " + encoded
        elif history is None:
            header = re.search(r"(?m)^已審核:[ \t]*(?:#[^\n]*)?$", frontmatter)
            if not header:
                return None
            at = header.end()
            updated = frontmatter[:at] + "\n  - " + encoded + frontmatter[at:]
        elif isinstance(matches[0], SequenceNode) and isinstance(history, list):
            node = matches[0]
            if node.flow_style:
                at = node.end_mark.index - 1
                if frontmatter[at] != "]":
                    return None
                prefix = ", " if history and not frontmatter[:at].rstrip().endswith(",") else " "
                updated = frontmatter[:at] + prefix + encoded + frontmatter[at:]
            else:
                at = node.end_mark.index
                start = frontmatter[:at]
                if not start.endswith("\n"):
                    start += "\n"
                updated = start + " " * node.start_mark.column + "- " + encoded + "\n" + frontmatter[at:]
        else:
            return None
        expected = {**before, "已審核": [*(history or []), stamp]}
        return updated if yaml.safe_load(updated) == expected else None
    except (ImportError, ValueError, TypeError, IndexError):
        return None
    except yaml.YAMLError:
        return None


def _writer_disabled(writer):
    """SCRUMBAN.json L41（PO-Goose 12-08～12-10 與 Arthur 定）：Processed 由寫卡席處理，管理 PO 只代作停用或失能的寫卡席。
    機器代收只收寫卡席已退役或不在現役名單的卡；讀不到名冊一律不收（PO-Heron 12-10 06:2x）。"""
    try:
        reg = json.loads((WORK / "Obsidian/BH/Harness/REGISTRY/CURRENT-SEATS.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    w = str(writer or "").strip()
    w = (reg.get("aliases") or {}).get(w, w)
    if not w or w in (reg.get("retired_seats") or {}):
        return bool(w)
    active = {s for k in ("Heron", "Goose", "Agent", "Wren") for s in (reg.get(k) or []) if isinstance(s, str)}
    return w not in active


def _is_resident(t):
    return str(_fm_field(t, "常駐") or "").strip().strip('"\'').lower() in ("true", "是", "yes")


def resident_keep(dry):
    """p1212-resident-keep（School-Heron 經協調者 12-12 22:14；PO-Heron 12-07 11:13 代收 plan卷｜School 的 PRR）：
    常駐卷（常駐: true）永遠不收。Arthur 只按 Processed、選擇空白或只選 LGTM、沒寫字＝已讀並認可內容 →
    欄改 Active（Arthur 12-06 00:43「只要還在ready代表我還沒讀」，所以不留 Ready）、選擇清空、已審核記一筆，卷留在 hot。
    欄＝Accepted 的常駐卷（席位或管理 PO 誤收）一律改回 Active，下一段照 BACK_LANES 移回 hot。
    Arthur 有寫字的 Processed 照舊移到 processing 給寫卷席，席位回完自己改回 Ready／Active。"""
    rows = []
    for d in [*hot_dirs(HOT), PROC]:
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.md")):
            if p.name.startswith(".") or CONFLICT.search(p.name) or not p.is_file():
                continue
            try:
                t = p.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if p.parent == HOT / "slides" or place(p, t) == "slides":
                continue  # WB owns slide lanes, including legacy files.
            if not t.startswith("---\n") or not _is_resident(t):
                continue
            ln = lane(p)
            if ln not in ("Processed", "Accepted"):
                continue
            f = _arthur_fields(t)
            sel = f.get("選擇") if isinstance(f, dict) else None
            lgtm_only = isinstance(sel, list) and all(str(x).strip().upper() == "LGTM" for x in sel)
            blank = isinstance(f, dict) and all(k == "選擇" for k in f) and (sel in (None, []) or lgtm_only) and not _arthur_marks(t)
            if ln == "Processed" and not blank:
                continue
            end = t.find("\n---", 4)
            fm = re.sub(r'^欄:.*$', "欄: Active", t[4:end], count=1, flags=re.M)
            if ln == "Processed":
                fm = re.sub(r'^選擇:[^\n]*(?:\n[ \t]+-[^\n]*)*', "選擇: []", fm, count=1, flags=re.M)
            why = "Arthur 選 LGTM／已讀" if ln == "Processed" else "常駐卷不收，Accepted 改回"
            stamp = "hot-mover " + time.strftime("%m-%d %H:%M") + " 常駐卷留 hot（" + why + "；欄改 Active）"
            updated = _append_review_stamp(fm, stamp)
            if updated is None:
                rows.append({"resident_keep_review": p.name, "reason": "已審核欄位無法安全追加，保留原卡"})
                continue
            try:
                import yaml
                after = yaml.safe_load(updated)
                if not isinstance(after, dict) or after.get("欄") != "Active":
                    rows.append({"resident_keep_review": p.name, "reason": "改寫後讀回不符，保留原卡"}); continue
                if ln == "Processed" and after.get("選擇") not in (None, []):
                    rows.append({"resident_keep_review": p.name, "reason": "選擇未清空，保留原卡"}); continue
            except Exception:
                rows.append({"resident_keep_review": p.name, "reason": "改寫後無法解析，保留原卡"}); continue
            if not dry:
                p.write_text("---\n" + updated + t[end:], encoding="utf-8")
            rows.append({"resident_keep": p.name, "from_lane": ln, "dir": d.name, "rule": "p1212-resident-keep"})
    return rows


def auto_accept(dry):
    """GLOBAL L146／L203／L231(c)：Arthur 按 Processed、其他與所有框都空白或只選 LGTM＝認可。
    寫卡席與管理 PO 都沒收時，超過 AUTO_ACCEPT_H 由機器代收成 Accepted（已審核記 hot-mover）；
    有寫字的不收，超過 BACKLOG_H 列進 processed-backlog.json 給寫卡席與管理 PO。常駐卷不收。"""
    rows, backlog, now = [], [], time.time()
    if not PROC.is_dir():
        return rows
    for p in sorted(PROC.glob("*.md")):
        if p.name.startswith(".") or CONFLICT.search(p.name):
            continue
        try:
            t = p.read_text(encoding="utf-8"); age_h = (now - p.stat().st_mtime) / 3600
        except (OSError, UnicodeError):
            continue
        if p.parent == HOT / "slides" or place(p, t) == "slides":
            continue  # WB owns slide lanes, including legacy files.
        current_lane=lane(p)
        if current_lane not in OUT_LANES or (current_lane=="Processed" and age_h < BACKLOG_H):
            continue
        resident = str(_fm_field(t, "常駐") or "").lower() in ("true", "是", "yes")
        f = _arthur_fields(t)
        sel = f.get("選擇") if isinstance(f, dict) else None
        lgtm_only = isinstance(sel, list) and all(str(x).strip().upper() == "LGTM" for x in sel)
        blank = isinstance(f, dict) and all(k == "選擇" for k in f) and (sel in (None, []) or lgtm_only) and not _arthur_marks(t)
        if current_lane!="Processed":blank=False
        item = {"card": p.name, "writer": _fm_field(t, "writer"), "管理 PO": _fm_field(t, "管理 PO"),
                "age_h": round(age_h, 1), "arthur_wrote": not blank, "resident": resident}
        item["lane"]=current_lane
        if (current_lane=="Processed" and blank and not resident and age_h >= AUTO_ACCEPT_H
                and _writer_disabled(item["writer"]) and _fm_field(t, "分類") in {"report","result"}
                and not re.search(r'(?m)^#{1,6} .*留言|!\[|\[\[.*\.(png|jpg|pdf)',t)):
            stamp = "hot-mover " + time.strftime("%m-%d %H:%M") + " 代收（Processed 沒寫字超過 %d 小時；P&R-PO-Heron-436）" % AUTO_ACCEPT_H
            end = t.find("\n---", 4)
            fm = re.sub(r'^欄:.*$', "欄: Accepted", t[4:end], count=1, flags=re.M)
            updated = _append_review_stamp(fm, stamp)
            if updated is None:
                rows.append({"auto_accept_review": p.name, "reason": "已審核欄位無法安全追加，保留原卡"})
                continue
            if not dry:
                p.write_text("---\n" + updated + t[end:], encoding="utf-8")
            rows.append({"auto_accept": p.name, "writer": item["writer"], "age_h": item["age_h"]})
        else:
            backlog.append(item)
    # 12-07 PO-Heron 21:26（Portal-Heron p1207-hm）：兩台都寫這檔會被 Syncthing 撞出 sync-conflict。
    # 只由改卡節點寫；內容（不算 age_h）沒變就不寫，age_h 以檔內 at 為準。
    if not dry and _NODE.get("node") == EDIT_NODE:
        try:
            def _sig(items):
                return [{k: v for k, v in it.items() if k != "age_h"} for it in items]
            try:
                old = json.loads(BACKLOG_OUT.read_text(encoding="utf-8"))
                same = _sig(old.get("items") or []) == _sig(backlog) and old.get("backlog_h") == BACKLOG_H
            except Exception:
                same = False
            if not same:
                BACKLOG_OUT.parent.mkdir(parents=True, exist_ok=True)
                _tmp = BACKLOG_OUT.with_name("." + BACKLOG_OUT.name + ".tmp")
                _tmp.write_text(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "backlog_h": BACKLOG_H,
                                            "items": backlog}, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(_tmp, BACKLOG_OUT)
        except OSError:
            pass
    return rows


def _is_primary_node():
    """Use the actual host. Losing the pointer is not a promotion."""
    node=socket.gethostname().lower().split('.')[0]
    try:
        from continuity.node import read
        doc=read(WORK/'.bh/Thread/.cluster/PRIMARY.json')
        prim=doc['primary']
        if (type(doc['term']) is not int or doc['term']<1
                or [k for k,v in doc['members'].items() if v['role']=='primary']!=[prim]):
            raise ValueError()
    except Exception:
        prim=''
    return node==prim,node,prim


# The designated editor can work independently. Heartbeats are evidence of
# progress, never an exclusive lease or proof that the editor stopped writing.
HB = WORK / "Obsidian/BH/agent/hot-mover/heartbeat.json"
def _edit_node():
    try:
        from continuity.node import read
        d=read(WORK/'.bh/Thread/.cluster/EDIT-NODE.json')
        if d['schema']=='bh/cluster-edit-node/v1' and re.fullmatch('[a-z][a-z0-9-]{0,30}',d['edit_node']):
            return d['edit_node']
    except Exception:
        pass
    return ""

EDIT_NODE = _edit_node()
STALE_S = int(os.environ.get("BH_HOT_MOVER_STALE_S") or 900)
_NODE = {}

def _writer_decision(node,prim,now=None,hb_path=None):
    if not EDIT_NODE:return False,'改卡節點待核，保留現況'
    if node==EDIT_NODE:return True,'edit-node'
    if node!=prim:return False,'本機未持有改卡權'
    now=time.time() if now is None else now
    try:
        hb=json.loads(Path(hb_path or HB).read_text(encoding='utf-8'))
        if hb['node']==EDIT_NODE and 0<=now-float(hb['epoch'])<=STALE_S:
            return False,'由改卡節點處理'
    except (OSError,ValueError,KeyError,TypeError,OverflowError):pass
    return False,'改卡節點心跳待核，須確認舊端停寫及正式換任後再接手'


def _beat(node, hb_path=None):
    hb_path = Path(hb_path or HB)
    hb_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = hb_path.with_name("." + hb_path.name + ".tmp")
    tmp.write_text(json.dumps({"node": node, "epoch": time.time(), "at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, hb_path)

def main():
    # PO-Heron r1666（PR-PO-Heron-428）：--help 只印說明；不認得的參數不搬卡、回 2
    _args = sys.argv[1:]
    if any(x in ("-h", "--help") for x in _args):
        print(__doc__); return 0
    _bad = [x for x in _args if x != "--dry-run"]
    if _bad:
        print("hot-mover：不認得的參數 " + " ".join(_bad) + "（只收 --dry-run、--help）", file=sys.stderr); return 2
    dry = "--dry-run" in sys.argv
    _isprim, node, prim = _is_primary_node()
    _NODE["node"] = node
    ok, why = _writer_decision(node, prim)
    if not dry and not ok:
        print("HOT_MOVER SKIP：%s（本機 %s，主節點 %s，改卡節點 %s）" % (why, node, prim, EDIT_NODE)); return 0
    if not dry and why == "edit-node":
        if _edit_node()!=node:
            print('HOT_MOVER HOLD：改卡節點已變更')
            return 0
        _beat(node)
    rows = conflicts(dry)
    rows += cold_guard(dry)
    # Older clients can write an old edition after migration. Never merge answers blindly.
    if (HUMAN/"投影片標註").exists():
        rows.append({"cold_alert":"投影片標註","reason":"舊播放器寫回 human 根，逐版核對 cold/slides/投影片標註，保留兩份"})
    rows += mirror_scrumban(dry)
    rows += ensure_answer_block(dry)
    rows += resident_keep(dry)  # p1212-resident-keep：常駐卷不收，先於代收
    rows += auto_accept(dry)
    rows += metabolize(dry)
    # p1209：hot 根目錄的卡先歸位到 卷／card／slides（Arthur 12-09 16:01「現在要分卷卡slide了」）
    for p in sorted(HOT.glob("*.md")) if HOT.is_dir() else []:
        if p.name.startswith(".") or CONFLICT.search(p.name) or not p.is_file():
            continue
        try:
            r = move(p, HOT / place(p), dry); r["place"] = True; rows.append(r)
        except OSError as exc:
            rows.append({"move_retry": p.name, "from": "hot", "reason": str(exc), "errno": exc.errno})
    for d, want, to in ([(h, OUT_LANES, PROC) for h in hot_dirs(HOT)] + [(PROC, BACK_LANES, None)]):
        if not d.is_dir():
            continue
        for p in sorted(d.glob("*.md")):
            if p.name.startswith(".") or CONFLICT.search(p.name):
                continue
            try:
                if not p.is_file():
                    continue
                if d == HOT / "slides":
                    continue  # WB owns slide lanes, including legacy files.
                ln = lane(p)
                if ln in want:
                    r = move(p, to or HOT / place(p), dry); r["lane"] = ln; rows.append(r)
            except OSError as exc:
                rows.append({"move_retry": p.name, "from": d.name,
                             "reason": str(exc), "errno": exc.errno})
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    if rows and not dry:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as f:
            for r in rows:
                f.write(json.dumps(dict(r, at=stamp), ensure_ascii=False) + "\n")
    for r in rows:
        print("HOT_MOVER", json.dumps(r, ensure_ascii=False))
    if not rows:
        print("HOT_MOVER 無需搬動")
    return 0


if __name__ == "__main__":
    sys.exit(main())
