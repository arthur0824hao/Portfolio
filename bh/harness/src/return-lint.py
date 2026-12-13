#!/usr/bin/env python3
"""Lint one reply (Markdown file) against the current Harness/RETURN-STRUCTURE.md before it is sent.

PO-Heron 2026-11-17：Arthur 指出 Sc.G 回件「return不符格式」。每席 tail 前把要回的內容寫成檔案，跑
    python3 <WORK_ROOT>/.bh/scripts/po/return-lint.py <reply.md>
PASS 才送；FAIL 印出每條差異（clause／expected／actual），修完重跑。測試或代看別席回覆時加 BH_RETURN_LINT_CHECK=1：只檢查、不寫任何狀態。共用 lib/circuit_lint.py 的版型解析。

PO-Heron 2026-11-18 r1270（Arthur 08:34 seat panel method、10:04 GO）：版型之外，再檢查回覆席位的
panel 是否允許 return（panel.py tail）。席位名取回覆第一行「｜」之前。是否強制由
Harness/WORKTIME/PANEL-ENFORCE.json 決定（"enforce": ["PO-Heron", ...] 或 "all"）；未列入的席位只印提示。

非 PO 席沿 RETURN-STRUCTURE〈非 PO 的 Goose return〉驗 Machine→閱讀區→Endstate，
不要求捏造 Circuit 座標、四段或 Grill。共同工具／交付物表、七／十欄與本席 panel
仍逐項驗證；PO 完整 Circuit 版型與其他 ingress 的預設嚴格規則不變。
"""
import re, json, os, subprocess, sys, time
from pathlib import Path
WORK = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
# 只檢查模式（PO-Heron 2026-12-14，PRR-PO-Heron-487）：BH_RETURN_LINT_CHECK=1 時不跑 panel tail（改 peek）、
# 不寫 queue-wait.json、不改 ledger 的 reported；給測試與代看別席回覆用，結果不能當放行。
CHECK_ONLY = os.environ.get("BH_RETURN_LINT_CHECK", "").strip() == "1"
sys.path.insert(0, str(WORK / ".bh/scripts/lib"))
from circuit_lint import _read_return_structure, _layout_diffs  # noqa: E402

ENFORCE = WORK / "Obsidian/BH/Harness/WORKTIME/PANEL-ENFORCE.json"


import root_return_gate
import worktime as wt


def panel_gate(text, raw=None):
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    seat = first.split("｜")[0].strip().lstrip("#").strip()
    try:
        cfg = json.loads(ENFORCE.read_text(encoding="utf-8"))
    except Exception:
        cfg = {"enforce": []}
    enforce = cfg.get("enforce") == "all" or seat in (cfg.get("enforce") or [])
    # Only the seat itself advances its panel (tail re-heads / writes a release). Anyone else linting
    # this report gets a read-only peek, advisory only (PO-Goose cry 2957cb067218, 2026-11-18).
    own = os.environ.get("BH_SEAT", "").strip() == seat and not CHECK_ONLY
    if own:
        plan = WORK / ".bh" / "Thread" / wt.kind_of(seat) / seat / "Plan"
        verdict = root_return_gate.for_seat(plan, seat)
        if verdict.status != "UNSCOPED":
            intents = re.findall(r"^Root return: (checkpoint|complete)[ \t]*$", text, re.MULTILINE)
            if len(intents) != 1 or not verdict.allows(intents[0]):
                return [{"clause": "ROOT_RETURN", "expected": "one matching Root return marker in Machine record",
                         "actual": verdict.status + " " + ", ".join(verdict.edges)}]
    r = subprocess.run([sys.executable, str(WORK / ".bh/scripts/po/panel.py"), "tail" if own else "peek", "--seat", seat],
                       capture_output=True, text=True, timeout=240)
    out = (r.stdout or r.stderr).strip()
    for line in out.splitlines():
        print("PANEL|", line)
    if r.returncode == 0:
        release = re.search(r"^PANEL RELEASE ([0-9a-f]{12})", out, re.MULTILINE)
        if own and raw and release and seat.endswith("-Goose"):
            import round_handoff
            try:
                print("HOT_HANDOFF", round_handoff.from_release(WORK, seat, text, raw, release[1]))
            except (OSError, ValueError, KeyError) as exc:
                print("HOT_HANDOFF UNKNOWN", str(exc))
        return []
    if not own:
        print("PANEL_GATE_ADVISORY", seat, "只檢查模式（BH_RETURN_LINT_CHECK=1），只讀 peek，這次結果不算放行" if CHECK_ONLY else "不是本席（BH_SEAT 未設成 " + seat + "），只讀 peek，不改它的 panel")
        return []
    if not enforce:
        print("PANEL_GATE_ADVISORY", seat, "未列入 PANEL-ENFORCE，本次只提示")
        return []
    return [{"clause": "PANEL_RELEASE", "expected": "panel.py tail 放行（RELEASE）", "actual": out.splitlines()[-1] if out else "no output"}]


def grill_card_gate(text):
    """R131L65：給 Arthur 的 grill 一律開卡。PO 回覆的 Grill 段若有題，每題要帶 BH-<n> 卡號
    （PO-Heron r1327；Arthur 2026-11-20 08:39「然後你grill不用開卡? PO就有特權?」）。"""
    m = re.search(r"^##\s*Grill\s*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL)
    if not m:
        return []
    items = [l for l in m.group(1).splitlines() if re.match(r"^\s*(?:\d+[.、)]|[-*])\s+\S", l)]
    bad = [l.strip()[:60] for l in items if not re.search(r"BH-\d+", l)]
    return [{"clause": "GRILL_CARD", "expected": "每題附 BH-<n> 卡號（R131L65）", "actual": b} for b in bad]


# r1672（Arthur 12-03 20:16「Harness的話就是認知難度 執行難度 還有token數量？」）：token 單獨出現多半是 LLM 字片成本，只有跟存取／權限字連用才算權限詞
AUTH_WORDS = re.compile(r"(?i)\b(?:role|auth|oauth|rbac|acl)\b|\b(?:access|api|bearer|refresh|auth|oauth)[ _-]?tokens?\b|tokens?\s*(?:權|授權|憑證|過期|外洩|洩漏)|權限|權杖|憑證|授權|角色權")
AUTH_WORDS_STUDY = re.compile(r"(?i)\b(?:role|auth|oauth|rbac)\b|權限|權杖|憑證|授權|角色權")


def auth_deferred_gate(text):
    """R131L120：功能完善前，給 Arthur 看的結論與 Grill 不出現 role／auth／權限類議題
    （Arthur 2026-11-20 13:13「權限都先不加 我們都功能完善再討論選項怎麼處理 在這之前我不要看到role阿，auth啊的問題」）。"""
    bad = []
    # r1671（Study-Heron 5c15a26920e1）：研究卡的 ACL 是會議名、token 是模型字片，Domain: Study 的卡不把這兩個字當權限詞
    _pat = AUTH_WORDS_STUDY if re.search(r"(?m)^Domain:\s*Study\b", text) else AUTH_WORDS
    for sec in ("結論", "Grill", "最新"):
        m = re.search(r"^##\s*" + sec + r"[^\n]*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL)
        if not m:
            continue
        _other = False  # PO-Heron 12-14 r0310：〈他席留言〉是別席寫的，不算本席談權限（School-Heron 801c491974a0）
        for l in m.group(1).splitlines():
            if re.match(r"^#{2,6}\s", l.strip()):
                _other = bool(re.match(r"^#{2,6}\s*他席留言", l.strip()))
            if _other:
                continue
            if re.match(r"\s*[-*]?\s*(?:\*\*)?gate(?:\*\*)?[：:]", l):  # r1690：gate 標籤「他持有的新憑證」是 R131L72 規定的五類之一，不是權限議題
                continue
            if _pat.search(re.sub(r"(?i)\brole\.json\b", "", re.sub(r"「[^」]*」", "「」", l))):  # PO-Heron 12-14 r0310：檔名 ROLE.json 不是權限議題  # r1692：Arthur 原話引文不算本席談權限
                bad.append(sec + "｜" + l.strip()[:60])
    return [{"clause": "AUTH_DEFERRED", "expected": "結論與 Grill 不談 role／auth／權限（R131L120）", "actual": b} for b in bad]


NO_CARD_LINE = re.compile(r"^回報卡[：:]\s*無\s*$", re.MULTILINE)
CARD_LINE = re.compile(r"^回報卡[：:]\s*`?Obsidian\.Main:(human/[^`\n]+?\.md)`?\s*$", re.MULTILINE)


def report_card(text):
    """v11（PO-Heron r1415；GLOBAL R131L141）：回覆裡「回報卡：Obsidian.Main:human/…」指到的卡。
    卡會被 hot-mover 在 hot／processing／accepted 之間搬，照檔名三處都找。回 (路徑, 內文) 或 (None, 錯誤)。"""
    m = CARD_LINE.search(text)
    if not m:
        return None, "回覆沒有「回報卡：Obsidian.Main:human/<…>.md」這一行"
    rel = m.group(1)
    main = WORK / "Obsidian/Main"
    name = rel.rsplit("/", 1)[-1]
    for cand in [main / rel] + [main / "human" / d / name for d in ("hot", "processing", "accepted")]:
        if cand.exists():
            return cand, cand.read_text(encoding="utf-8")
    return None, "找不到卡：" + rel


def report_card_gate(path, card):
    if path is None:
        return [{"clause": "REPORT_CARD", "expected": "回報卡存在（RETURN-STRUCTURE v11）", "actual": card}]
    bad = []
    try:
        import yaml
        fm = yaml.safe_load(card.split("---\n")[1])
        if not isinstance(fm, dict):
            raise ValueError("frontmatter 不是 mapping")
    except Exception as e:  # noqa: BLE001
        bad.append({"clause": "REPORT_CARD", "expected": "卡的 frontmatter 用 yaml 讀得過", "actual": str(e)[:80]})
    # 卡片版面（Arthur 2026-11-23 11:20：最新在最上，緊接狀態、目前，下面才是歷史；PO-Heron r1457）：要有「## 最新」，p&r 可在歷史裡（### p&r）。
    # r1655：四段版面 最新／目前／回答／歷史（Arthur 2026-12-03 02:49／02:53 Study-Heron chat「最新(新進來的)／目前(之前的 有更動要我看的=residual)／回答(就是回答區與狀態)／歷史(之前的 沒有新的我不需要看)」（Study-Heron 6af813d8231d 轉；PO-Heron r1655））；舊名「## 狀態」仍認
    m_new = re.search(r"^##\s*最新", card, re.MULTILINE)
    m_ans = re.search(r"^## (回答|狀態)\s*$", card, re.MULTILINE)
    if not m_new:
        bad.append({"clause": "REPORT_CARD", "expected": "卡上有「## 最新」且在「## 回答」之前", "actual": path.name[:60]})
    elif m_ans and m_ans.start() < m_new.start():
        bad.append({"clause": "REPORT_CARD", "expected": "「## 最新」在「## 回答」之前", "actual": path.name[:60]})
    # PO-Heron 12-14 r0310：drift BP 卡的六欄 PRR 樹直接放在「## 最新」下（card-lint CARD_PRR_TREE 驗），可以當回報卡（School-Heron 801c491974a0）
    if not re.search(r"^#{2,3}\s*(?:p&r|prr)\s*$", card, re.MULTILINE | re.IGNORECASE) and not (path.name.startswith("回報：drift BP｜") and "這層怎麼讓錯誤一定會出現" in card):
        bad.append({"clause": "REPORT_CARD", "expected": "卡上有 p&r 表（## p&r 或歷史裡的 ### p&r）", "actual": path.name[:60]})
    if not m_ans or "meta-bind-button" not in card:
        bad.append({"clause": "REPORT_CARD", "expected": "卡有範本下半段（## 回答、按鈕）", "actual": path.name[:60]})
    return bad


def hot_watch_gate(text, seat):
    """R131L121：給 Arthur 看的都在 Main/human/hot 放指標筆記；arthur.watch 只寫 hot 裡的筆記
    （Arthur 2026-11-20 14:49「以後要給我看的東西要在main/human/hot中 那裡要有且僅有我當輪要看的」）。"""
    m = re.search(r"^\s*(?:[-*]\s+)?arthur\.watch[：:]\s*(.*)$", text, re.MULTILINE)
    if not m:
        return []
    val = m.group(1).strip()
    if val in ("", "無"):
        return []
    hot = WORK / "Obsidian/Main/human/hot"
    bad = []
    # 卡名本身會有「、」「，」：只在「.md」之後的分隔符切（PO-Heron r1542）
    for item in [x.strip() for x in re.split(r"(?<=\.md)\s*[、,，]\s*", val) if x.strip()]:
        pre = "Obsidian.Main:human/hot/"
        if not item.startswith(pre):
            bad.append(item[:60])
        elif item[len(pre):].count("/") != 1 or item[len(pre):].split("/", 1)[0] not in ("卷", "card", "slides"):
            # p1209 Arthur 12-09 16:01「現在要分卷卡slide了」：hot 分 卷／card／slides，根目錄不放卡
            bad.append("要寫 hot/<卷|card|slides>/<檔名>｜" + item[:60])
        elif not (hot / item[len(pre):]).is_file():
            bad.append("不存在｜" + item[:60])
        elif not re.search(r"^(?:seat|writer):\s*\"?" + re.escape(seat) + r"\"?\s*$", (hot / item[len(pre):]).read_text(encoding="utf-8"), re.MULTILINE):  # hot 改成卡後寫的席位在 writer（Study-Heron r829）
            bad.append("metadata 的 writer 不是本席｜" + item[:60])
    return [{"clause": "HOT_WATCH", "expected": "arthur.watch 只寫 Obsidian.Main:human/hot/<指標筆記>，metadata 的 seat 是本席（R131L123）", "actual": b} for b in bad]


def _panel_checks(seat):
    """Hard checks (items with "check") on this seat's compiled panel (GLOBAL + CLUSTER + LOCAL)."""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("bh_panel", WORK / ".bh/scripts/po/panel.py")
        mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
        return {x.get("check") for x in mod.compile_panel(seat)["items"] if x.get("check")}
    except Exception as e:  # panel unreadable: the panel gate reports it; the sensor stays silent
        print("PNR_SENSOR_SKIP", seat, type(e).__name__)
        return set()


def _pr_rows(seat):
    path = WORK / "Obsidian/BH/agent" / seat / "PR.md"
    if not path.exists():
        return None
    rows, header = {}, None
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if cells[0] == "編號":
            header = cells
        elif header and re.fullmatch(r"[A-Za-z]*-?(?:P&R|PRR)-[A-Za-z0-9-]*\d+|(?:P&R|PRR)-[A-Za-z0-9-]*\d+", cells[0]) and len(cells) >= len(header):
            rows[cells[0]] = dict(zip(header, cells))
    return rows


def next_wake_gate(text, seat):
    """R131L128 自醒（Arthur 2026-11-21 20:34「每個heron在worktime tail都要重設下次自醒的時間」）。
    panel 有 check:next_wake 的席位：Endstate 觸發點要有「下次自醒 <YYYY-MM-DD HH:MM>」，時間在未來且不超過 8 天。"""
    if "next_wake" not in _panel_checks(seat):
        return []
    # r1710（Arthur 2026-12-07 01:05）：Finch 集群只有 PO-Finch 自醒，<Domain>-Finch 按需叫醒，不要求排下次自醒
    if (seat or "").endswith("-Finch") and seat != "PO-Finch":
        return []
    # 2026-12-07 19:13 Finch 改名回 Heron（bh.mem 1000008289）：只有 PO-Heron 自醒，<Domain>-Heron 按需叫醒
    if (seat or "").endswith("-Heron") and seat != "PO-Heron":
        return []
    from datetime import datetime, timedelta, timezone
    tz = timezone(timedelta(hours=8)); now = datetime.now(tz)
    # PO-Heron r1689：Endstate 之後的附註行（例「Endstate 雙寫給 PO-Goose」）會讓 split 切到最後一段而漏掉觸發點；先按「## Endstate」標題切
    _hs = re.split(r"^#{1,3}\s*Endstate\s*$", text, flags=re.M)
    body = _hs[-1] if len(_hs) > 1 else text.split("Endstate")[-1]
    line = next((l for l in body.splitlines() if re.search(r"觸發點(?:\*\*)?\s*[：:]", l)), "")  # r1689：容許「**觸發點**：」粗體
    m = re.search(r"下次自醒\s*(\d{4})-(\d{2})-(\d{2})[ T](\d{1,2}):(\d{2})", line)
    if not m:
        return [{"clause": "NEXT_WAKE", "expected": "Endstate 觸發點寫「下次自醒 YYYY-MM-DD HH:MM（理由）」（R131L128）", "actual": line.strip()[:160]}]
    at = datetime(*map(int, m.groups()), tzinfo=tz)
    if not (now < at <= now + timedelta(days=8)):
        return [{"clause": "NEXT_WAKE", "expected": "下次自醒在未來且不超過 8 天", "actual": at.isoformat()}]
    return []


def pr_sensor_gate(text, seat):
    """P&R sensor（Arthur 2026-11-21 13:01 對 Study-Heron「可以 p&r你就繼續記錄 我會讓PO去把他的panel加一個p&rsensor」，
    對 PO-Heron「加吧」；PO-Heron r1349）。panel 有 check:pr_sensor 的席位，回覆前驗：
      1. 回覆 p&r 表每一列都指到 P&R 帳的一列（P&R-<席>-<n> 或「帳 <n>」），且帳上有這一列；
      2. 被指到的那一列，最後更新是今天（台北時間），也就是真的寫進帳，不是只寫在回覆；
      3. 誰能解是本席的 open 列，今天至少推進一列（R131L125「持續處理掉」）。"""
    if "pr_sensor" not in _panel_checks(seat):
        return []
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=8)))
    today = now.strftime("%m-%d")
    # Owl cry 2026-11-21 13:24：帳的日期有 MM-DD 與 YYYY-MM-DD 兩種寫法；年份有寫就要對上今年。
    def _is_today(cell):
        c = cell.strip().replace("/", "-")
        if re.match(r"\d{4}-\d{2}-\d{2}", c):
            return c[:10] == now.strftime("%Y-%m-%d")
        return c.startswith(today)
    rows = _pr_rows(seat)
    clause = "PNR_SENSOR"
    if rows is None:
        return [{"clause": clause, "expected": f"Obsidian.BH:agent/{seat}/PR.md 存在（R131L125）", "actual": "沒有這個檔"}]
    bad = []
    m = re.search(r"^(?:#+\s*|\*\*)(?:p&r|prr)(?:\*\*)?[^\n]*\n(.*?)(?=^#{1,3}\s|\Z)", text, re.MULTILINE | re.DOTALL | re.IGNORECASE)
    table = []
    if m:
        for line in m.group(1).splitlines():
            if line.strip().startswith("|"):
                table.append(line)
            elif table:
                break
    if table and table[0].strip().strip("|").split("|")[0].strip() == "層":
        table = ["", ""] + [l for l in m.group(1).splitlines() if "Loss" in l]  # PO-Heron r1684：新版 P&R 的帳號寫在 Loss 行
    for line in table[2:]:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not any(cells) or cells[0] in ("無", "—", "-"):
            continue
        # 各席編號寫法不同（P&R-<席>-n、P&R-n、P&R-M-n、SH-P&R-n）：認帳上實際有的編號，或「帳 n」對到結尾數字 n 的那一列。
        ids = {k for k in rows if re.search(r"(?<![\w-])" + re.escape(k) + r"(?![\w-])", line)}
        for n in re.findall(r"帳\s*(\d+)", line):
            hit = [k for k in rows if int(re.findall(r"\d+", k)[-1]) == int(n)]
            ids |= set(hit) if hit else {"帳 " + n}
        for pre_, n in re.findall(r"(P&R|PRR)-" + re.escape(seat) + r"-(\d+)", line):
            if f"{pre_}-{seat}-{n}" not in rows:
                ids.add(f"{pre_}-{seat}-{n}")
        if not ids:
            bad.append({"clause": clause, "expected": "p&r 每列寫明對到帳上哪一列（帳上的編號，或「帳 <n>」）", "actual": cells[0][:60]})
            continue
        for k in sorted(ids):
            row = rows.get(k)
            if row is None:
                bad.append({"clause": clause, "expected": f"{k} 在 P&R 帳上", "actual": "帳上沒有這一列｜" + cells[0][:40]})
            elif not _is_today(row.get("最後更新", "")):
                bad.append({"clause": clause, "expected": f"{k} 今天（{today}）更新過帳", "actual": "最後更新 " + row.get("最後更新", "")[:16]})
    mine = [r for r in rows.values() if r.get("狀態", "").startswith("open")
            and (seat in r.get("誰能解", "") or r.get("誰能解", "").startswith("我"))]
    if mine and not any(_is_today(r.get("最後更新", "")) for r in mine):
        bad.append({"clause": clause, "expected": "誰能解＝本席的 open 列，今天至少推進一列（R131L125）",
                    "actual": f"{len(mine)} 列 open，今天都沒更新"})
    return bad


BLOCKED_WORDS = re.compile(r"(?i)classifier|auto mode|被系統擋|被平台擋|平台擋下|安全層|被擋|permission[^|]*denied")  # P&R-206：22:08 寫「安全層擋」沒被認出


def _loom_exists(name):
    """blocked loom 在 blocked-looms/（含 returned/）、放行後在 Loom&Weave 根目錄或 history/origins/<sha>/，或記在 RELEASED.jsonl。"""
    root = WORK / ".bh" / "Loom&Weave"
    bl = root / "blocked-looms"
    if (root / name).exists() or (bl.is_dir() and any(bl.rglob(name))):
        return True
    if any((root / "history" / "origins").glob("*/" + name)):  # 放行後 Weaver 收進 history/origins/<sha>/
        return True
    rel = bl / "RELEASED.jsonl"
    return rel.exists() and name in rel.read_text(encoding="utf-8", errors="replace")


def blocked_loom_gate(text):
    """R131L118：平台或 classifier 擋下的動作走 bh-engine → loom → blocked loom，請 Arthur 手動排最後。
    Machine 工具表裡「失敗原因」寫到 classifier／被系統擋的列，fallback 欄必須寫 blocked loom 的 zip 檔名，
    而且那個檔真的在 .bh/Loom&Weave 底下（blocked-looms/ 等放行，放行後在根目錄或 returned/）。
    PO-Heron r1421（P&R-PO-Heron-97；Study-Heron r883 提出：本席與 Study-Heron 都把被擋的動作寫成叫 Arthur 貼命令）。"""
    m = re.search(r"^##\s*Machine\s*$(.*?)(?=^##\s|\Z)", text, re.MULTILINE | re.DOTALL)
    if not m:
        return []
    rows = [l for l in m.group(1).splitlines() if l.strip().startswith("|")]
    hdr = None
    _pi = None
    bad = []
    for l in rows:
        cells = [c.strip() for c in l.strip().strip("|").split("|")]
        if "失敗原因" in cells and "fallback" in cells:
            hdr = (cells.index("失敗原因"), cells.index("fallback"))
            _pi = next((i for i, c in enumerate(cells) if c.startswith("目的")), None)  # r1692：classifier 訊息三類都一樣，判 a1／a2 要看被擋的動作本身（GLOBAL〈六〉(a2)）
            continue
        if "BH 座標" in cells or "檔案／產物" in cells:  # PO-Heron r1532：換到交付物表就停用工具表的欄位
            hdr = None
            continue
        if hdr is None or len(cells) <= max(hdr) or all(re.fullmatch(r":?-+:?", c) for c in cells if c):
            continue
        why, fb = cells[hdr[0]], cells[hdr[1]]
        if not (BLOCKED_WORDS.search(why) or (HARD_REFUSAL_WORDS.search(why) and not TECH_REFUSAL.search(why))):  # r1654：硬拒絕也算被擋；r1689 剔除網路 refused
            continue
        # School-Heron 1994845b719b（11-23）：claude.ai 排程這類不是 CLI 做得到的被擋動作包不出 loom；
        # fallback 寫「無 loom：非 CLI＋理由」就放行（PO-Heron r1447）。
        if re.search(r"無\s*loom[:：]\s*非\s*CLI\S*\s*\S", fb, re.I):
            continue
        names = re.findall(r"[\w.\-]+\.zip", fb)
        kind = blocked_kind(why + " " + (cells[_pi] if _pi is not None and _pi < len(cells) else ""))
        if kind == "a2":  # 安全審核：Arthur 本人做，不打 blocked loom
            if names or not re.search(r"Arthur", fb):
                bad.append(("BLOCKED_SECURITY", "安全類被擋（憑證、金鑰、帳號權限、安全設定、對外入口）fallback 寫交 Arthur 本人做，不打 blocked loom（GLOBAL〈六〉(a2)）", f"{why[:30]}｜fallback={fb[:40]}"))
            continue
        if kind == "a3":  # 平台硬拒絕：停，不重送
            if names or resends(fb) or not re.search(r"停", fb):
                bad.append(("BLOCKED_HARD_REFUSAL", "平台硬拒絕 fallback 寫「停」並報原文與影響，不用 Weaver／loom 重送（GLOBAL〈六〉(a3)）", f"{why[:30]}｜fallback={fb[:40]}"))
            continue
        found = [n for n in names if _loom_exists(n)]
        if not found:
            bad.append(("BLOCKED_LOOM", "需要審核被擋的列 fallback 寫 .bh/Loom&Weave 裡實際存在的 blocked loom zip 檔名（R131L118；GLOBAL〈六〉(a1)）", f"{why[:30]}｜fallback={fb[:40]}"))
    return [{"clause": c, "expected": e, "actual": a} for c, e, a in bad]


SECURITY_WORDS = re.compile(r"安全審核|安全類|安全性審核|憑證|金鑰|密碼|帳號|權限設定|權限與|安全設定|稽核|對外入口|credential|secret|password|api[ _-]?key|oauth|ssh key|security review", re.I)
HARD_REFUSAL_WORDS = re.compile(r"硬拒絕|明確拒絕|沒有核准途徑|usage policy|不得以其他工具|cannot help|refus", re.I)
# PO-Heron r1689：SSH／網路的 refused（「Session open refused by peer」「Connection refused」）是技術失敗，走 (b)，不是平台硬拒絕
TECH_REFUSAL = re.compile(r"(connection|session open|connect)[^|]{0,24}refused|refused by peer|ECONNREFUSED|\bREFUSED_[A-Z_]{3,}", re.I)  # r1692：BH 自己的攔截碼（例 harness-mirror REFUSED_CLAIM_LINT）照 GLOBAL R131L13 算技術失敗，不是平台硬拒絕
# r1655（PO-Goose 962d72a4df8b）：硬拒絕列 fallback 寫「改用 Weaver／loom／其他工具重送」要抓；先剔掉否定片語（「不用 Weaver 重送」）再比
RESEND_WORDS = re.compile(r"重送|重發|再送|重新送|改用|換用|另一個?工具|其他工具|Weaver|loom|blocked-looms|\.zip", re.I)
NEGATED = re.compile(r"(不|勿|禁止|不得|不能|不再|沒有|未|別)[^，,；;。|]{0,16}")


def resends(fb):
    return bool(RESEND_WORDS.search(NEGATED.sub("", fb or "")))


def blocked_kind(why):
    """GLOBAL〈六〉Fallback chain (a)（PO-Heron r1654；Arthur 12-02 23:33、23:44）：a1 需要審核／a2 安全審核／a3 平台硬拒絕。"""
    if HARD_REFUSAL_WORDS.search(why or ""):
        return "a3"
    if SECURITY_WORDS.search(why or ""):
        return "a2"
    return "a1"


def blocked_misuse_gate(text, seat):
    """r1653（Arthur 12-02 23:13–23:44）：(1) 回覆或卡上叫 Arthur「說做」「上移」而不是打 blocked loom；
    (2) blocked-looms 裡本席的包 BLOCKED.json 自寫「不是被平台擋下」＝沒被擋卻排給 Arthur。"""
    bad = []
    for m in re.finditer(r"請(你|Arthur)?說[「『]?做[」』]?|說[「『]做[」』]|給你上移|你（上移）|等你上移", text):
        ctx = text[max(0, m.start() - 40):m.end() + 40]
        if not re.search(r"不在 chat|不得|不要|不准|原為|舊句|刪", ctx):
            bad.append({"clause": "BLOCKED_CHAT_ASK", "expected": "被平台擋下照 BLOCKED-LOOM 打包開卡；其他 loom 放根目錄由 Weaver 執行，不叫 Arthur 說做或上移", "actual": ctx.replace("\n", " ")[:80]})
    bl = Path(os.environ.get("WORK_ROOT") or os.path.expanduser("~/Work")) / ".bh/Loom&Weave/blocked-looms"
    if bl.is_dir() and seat:
        import zipfile
        for z in sorted(bl.glob(seat + "-*.zip")):
            try:
                j = json.loads(zipfile.ZipFile(z).read("BLOCKED.json"))
            except Exception:
                continue
            if "不是被平台擋下" in str(j.get("block_message_raw", "")):
                bad.append({"clause": "BLOCKED_LOOM_MISUSE", "expected": "blocked-looms 只放 (a1) 需要審核被擋的包（Arthur 12-02 23:33、23:44）", "actual": z.name})
            elif blocked_kind(str(j.get("blocked_action", "")) + " " + str(j.get("block_message_raw", ""))) != "a1":
                bad.append({"clause": "BLOCKED_LOOM_MISUSE", "expected": "安全類交 Arthur 本人、平台硬拒絕停，都不進 blocked-looms（GLOBAL〈六〉(a2)(a3)）", "actual": z.name})
    return bad


def card_lint_gate(seat, hours=6.0):
    """Arthur 2026-11-24 17:33「drift:寫完卡要自動化lint:你多次誤用plugin」：回覆前檢查本席最近改過的 Human 卡。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location("card_lint", str(Path(__file__).with_name("card-lint.py")))
    if spec is None or not seat:
        return []
    mod = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(mod)
        return [b for c in mod.recent_cards(seat, hours) for b in mod.lint_card(c)]
    except Exception as exc:  # 檢查器本身壞了也要擋，不靜默放行
        return [{"clause": "CARD_LINT_ERROR", "expected": "card-lint 可執行", "actual": repr(exc)[:200]}]


LEDGER_PENDING = []


def blocked_ledger_gate(text, seat):
    """PO-Heron r1532（P&R-206；Arthur 11-24 23:33）：被擋當刻記進本席 Plan/blocked-ledger.jsonl；
    未回報的每一筆，回覆裡要出現它的 id（Machine 表那一列），否則 FAIL。回覆 PASS 後標成已回報。"""
    import glob
    work = Path(__file__).resolve().parents[3]
    hits = glob.glob(str(work / ".bh/Thread/*" / seat / "Plan/blocked-ledger.jsonl")) if seat else []
    bad = []
    for h in hits:
        for line in Path(h).read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("reported"):
                continue
            LEDGER_PENDING.append((h, rec.get("id")))
            if rec.get("id") and rec["id"] not in text:
                bad.append({"clause": "BLOCKED_LEDGER", "expected": "本席被擋紀錄的每一筆 id 寫進 Machine 表（R131L118、P&R-206）", "actual": f"{rec.get('id')} 未出現：{str(rec.get('target', ''))[:80]}"})
    return bad


def mark_ledger_reported():
    for h in {h for h, _ in LEDGER_PENDING}:
        p = Path(h)
        out = []
        for line in p.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
                rec["reported"] = True
                out.append(json.dumps(rec, ensure_ascii=False))
            except Exception:
                out.append(line)
        p.write_text("\n".join(out) + "\n", encoding="utf-8")


def report_card_fresh_gate(text, seat, minutes=45):
    """PO-Heron r1532（Arthur 11-24 23:33「insertion error:回報卡」）：回報卡要是本席這一輪寫的卡，
    不能沿用舊卡。檢查檔案存在、writer＝本席、最近 minutes 分鐘內改過。"""
    import re as _re, time as _t
    m = _re.search(r"^回報卡：`?Obsidian\.Main:([^`\n]+?)`?\s*$", text, _re.M)
    if not m:
        return []
    work = Path(__file__).resolve().parents[3]
    card = work / "Obsidian/Main" / m.group(1).strip()
    if not card.exists():
        return [{"clause": "REPORT_CARD", "expected": "回報卡檔案存在", "actual": str(card)[-120:]}]
    bad = []
    head = card.read_text(encoding="utf-8")[:3000]
    wm = _re.search(r"^writer:\s*(.+)$", head, _re.M)
    if not wm or wm.group(1).strip() != seat:
        bad.append({"clause": "REPORT_CARD", "expected": f"回報卡 writer＝{seat}", "actual": (wm.group(1).strip() if wm else "無 writer")})
    age = (_t.time() - card.stat().st_mtime) / 60
    if age > minutes:
        bad.append({"clause": "REPORT_CARD", "expected": f"回報卡是本輪寫的（{minutes} 分鐘內改過）", "actual": f"{age:.0f} 分鐘前改過：{m.group(1)[-80:]}"})
    return bad


def action_card_gate(text, seat):
    """PO-Heron r1534（Study-Heron BP；Arthur 11-25 01:31「drift:有決策都應寫卡:383是三小」）：
    Endstate「通知/action」不是「無」時，要寫出 Obsidian.Main:human/ 卡的完整座標，
    卡要存在（hot 或已被移到 human/ 其他欄）且 writer＝本席；只寫「hot 裡某某卡」不放行。"""
    import re as _re
    # r1690：容許「**通知/action**：」粗體與下一行起的子項（之前粗體寫法整條檢查沒跑）
    m = _re.search(r"^(\s*)[-*]?\s*(?:\*\*)?通知/action(?:\*\*)?[：:][ \t]*(.*)$", text, _re.M)
    if not m:
        return []
    sub = []
    for ln in text[m.end():].splitlines()[1:]:
        if ln.strip() and len(ln) - len(ln.lstrip()) > len(m.group(1)):
            sub.append(ln.strip())
        else:
            break
    val = (m.group(2) + " " + " ".join(sub)).strip()
    if _re.fullmatch(r"(action[：:]\s*)?無[。]?", val):
        return []
    paths = _re.findall(r"Obsidian\.Main:(human/[^`\n]+?\.md)", val)
    if not paths:
        return [{"clause": "ACTION_CARD", "expected": "通知/action 寫出卡的完整座標 `Obsidian.Main:human/<欄>/<檔名>.md`", "actual": val[:120]}]
    work = Path(__file__).resolve().parents[3]
    bad = []
    for rel in paths:
        card = work / "Obsidian/Main" / rel
        if not card.exists():
            moved = list((work / "Obsidian/Main/human").glob("*/" + Path(rel).name))
            card = moved[0] if moved else None
        if card is None:
            bad.append({"clause": "ACTION_CARD", "expected": "通知/action 的卡存在", "actual": rel[-100:]})
            continue
        wm = _re.search(r"^writer:\s*(.+)$", card.read_text(encoding="utf-8")[:3000], _re.M)
        if not wm or wm.group(1).strip() != seat:
            bad.append({"clause": "ACTION_CARD", "expected": f"通知/action 的卡 writer＝{seat}", "actual": (wm.group(1).strip() if wm else "無 writer") + "：" + rel[-60:]})
    return bad


def pr_action_card_gate(text):
    """PO-Finch 12-07（Arthur 2026-12-07 16:07「以後有這種pull都寫action card進來」，bh.mem 1000008287；PRR-PO-Finch-11）：
    回覆提到 GitHub PR 連結，而同一行沒寫已合併／已關閉，就要有一張「分類: action」的卡含同一連結
    （Obsidian.Main:human/ 或 scrumban/processing）。"""
    import re as _re
    urls = []
    for ln in text.splitlines():
        for u in _re.findall(r"https://github\.com/[\w.-]+/[\w.-]+/pull/\d+", ln):
            if not _re.search(r"已合併|合併了|merged|已關閉|closed|已結案", ln, _re.I) and u not in urls:
                urls.append(u)
    if not urls:
        return []
    work = Path(__file__).resolve().parents[3]
    cards = list((work / "Obsidian/Main/human").glob("*/*.md")) + list((work / "Obsidian/Main/scrumban/processing").glob("*.md"))
    bodies = []
    for c in cards:
        try:
            t = c.read_text(encoding="utf-8")
        except Exception:
            continue
        if _re.search(r"^分類:\s*action\s*$", t[:3000], _re.M):
            bodies.append(t)
    return [{"clause": "PR_ACTION_CARD", "expected": "要 Arthur 處理的 PR 當輪寫一張「分類: action」卡進 hot，卡內附同一連結（GLOBAL〈卷面與卡片〉卡種與卷種 (4)；Arthur 12-07 16:07）", "actual": u}
            for u in urls if not any(u in b for b in bodies)]


def hot_link_only_gate(seat):
    """PO-Heron r1536（Study-Heron BP；Arthur 11-25 00:39 WB「hot中不得只放一個連結 詳情有規定」，R131L154）：
    本席在 human/hot 的卡，「## 狀態」之前只有連結、沒有內容或副本就不放行（同 study/obs_annot_sensor.py 的判準）。"""
    import re as _re
    work = Path(__file__).resolve().parents[3]
    hot = work / "Obsidian/Main/human/hot"
    bad = []
    for f in sorted(hot.glob("*.md")) if hot.is_dir() else []:
        t = f.read_text(encoding="utf-8")
        if not _re.search(r"(?m)^writer:\s*" + _re.escape(seat) + r"\s*$", t):
            continue
        e = t.find("\n---\n", 4)
        body = t[e + 5:] if (t.startswith("---\n") and e > 0) else t
        _ma = _re.search(r"\n## (回答|狀態)\s*\n", body)
        st = _ma.start() if _ma else -1
        head = body[:st] if st > 0 else body
        links = _re.findall(r"obsidian://|\[\[", _re.sub(r"`[^`\n]*`", "", head))
        rest = _re.sub(r"\(obsidian://[^)]*\)|!?\[\[[^\]]*\]\]|https?://\S+|`[^`]*`|^#.*$|\s+", "", head, flags=_re.M)
        if links and len(rest) < 200 and "副本" not in body:
            bad.append({"clause": "HOT_LINK_ONLY", "expected": "hot 卡放內容或副本，不只放連結（R131L154）", "actual": f.name[-80:]})
    return bad


def queue_dfs_gate(text):
    """PO-Heron r1539（Arthur 11-25 08:11「drift:worktime應DFS推進所有queue topics:你為什麼只推一個就return了? 一個推到不能推了就下一個 直到DFS」；GLOBAL R131L155）：
    Endstate queue_topics 每一項後面要用全形括號寫「推到哪裡停、為什麼不能再推」（等誰、Arthur gate、外部條件、排在哪件之後）。
    沒寫停點的項目＝這輪沒有推到底。"""
    import re as _re
    m = _re.search(r"^\s*[-*]?\s*(?:\*\*)?queue_topics(?:\*\*)?[：:]\s*(.+)$", text, _re.M)  # r1690：容許「**queue_topics**：」粗體，之前粗體寫法整條檢查沒跑
    if not m:
        return []
    val = m.group(1).strip()
    if val in ("無", "[]", "無。"):
        return []
    items, depth, cur = [], 0, ""
    for ch in val:
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        if ch in "、；" and depth == 0:  # PO-Heron 12-13：分項也認「；」（School-Heron 17063c4d57c4）
            items.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur.strip())
    stop = _re.compile(r"[（(][^）)]*(等|Arthur|gate|卡在|卡住|外部|排在|依賴|回件|不能|無法|手動|勾)[^）)]*[）)]")
    bad = [it for it in items if not stop.search(it)]
    # PO-Heron r1680（Study-Heron drift BP 12-05 20:03 提案二；Arthur 12-05 19:15「其他人沒醒 對應的domain llm該怎麼做?」；GLOBAL R131L166 一條龍、R131L102）：
    # 停點寫「等／卡在別席」時，同一括號要寫本席自己做了什麼（本席、自己、已做、一條龍）；只寫等別人＝把本席的活留成殘項。
    other = _re.compile(r"[（(][^）)]*(等|卡在|卡住|依賴|回件)[^）)]*([A-Za-z]+-(?:Heron|Goose)|對位席|別席)[^）)]*[）)]")
    # PO-Heron r1690 採 PO-Goose r1679 v2（ea14efb1f6e6）QUEUE_SELF 這一段；r1680 反審（e37892915f5b）：「本席沒做」「本席以後再做」不算已做
    mine = _re.compile(
        r"[(（，、；。]\s*(?:(?:本輪|當輪)\s*)?"
        r"(?:(?:本席|自己|我)\s*(?:(?:本輪|當輪)\s*)?(?:已(?:經)?|剛(?:剛)?)?|已(?:經)?|剛(?:剛)?)"
        r"(?:做|完成|實作|實查|寫|回|讀|核|驗|對帳|查|測|跑|交|送|寄|採|更新|比對|整理|備妥|打包|開卡|審|修|併)"
        r"(?!不了|不到|不成|不動|不起)|一條龍|接手"
    )
    waits = [it for it in items if it not in bad and other.search(it) and not mine.search(other.search(it).group(0))]
    out = []
    if waits:
        out.append({"clause": "QUEUE_SELF", "expected": "停點寫等別席時，同一括號寫本席自己做了什麼；對位席滿一輪沒動靜就一條龍自己做（R131L166）", "actual": "、".join(waits)[:160]})
    if bad:
        return out + [{"clause": "QUEUE_DFS", "expected": "queue_topics 每項括號寫停點：推到哪、為什麼不能再推（R131L155）", "actual": "、".join(bad)[:160]}]
    return out


def disable_field_gate(raw_text, seat):
    """PO-Heron r1692（P&R-PO-Heron-464；Arthur 2026-12-07 09:59「你的panel在說謊」）：PO 的 Endstate disable 欄
    要跟 Plan/thread-stall.json 的 disable 名單一致（本席連續多輪手寫 0）。只查 PO 席。"""
    import re as _re, json as _json
    if not seat or not seat.startswith("PO-"):
        return []
    m = _re.search(r"^\s*[-*]?\s*(?:\*\*)?disable(?:\*\*)?[：:]\s*(.+)$", raw_text, _re.M)
    if not m:
        return []
    try:
        dis = _json.loads((WORK / ".bh/Thread/Heron/PO-Heron/Plan/thread-stall.json").read_text(encoding="utf-8")).get("disable", {})
    except Exception:
        return []
    line = m.group(1)
    missing = [w for w in dis if not _re.search(r"(?<![\w-])" + _re.escape(w) + r"(?![\w-])", line)]
    if missing:
        return [{"clause": "DISABLE_FIELD", "expected": "Endstate disable 欄列出 thread-stall.json disable 全部席位（" + "、".join(dis) + "）", "actual": "缺 " + "、".join(missing)}]
    return []


def harness_receipt_gate(seat):
    """PO-Heron r1692（GLOBAL〈〇〉；Arthur 2026-12-07 11:2x「揮鞭子這件事要自動化」，School-Heron fe2c196e9d37 草案）：
    回覆前本席 Plan/harness-read.json 的 revision 要等於 current.json；沒有收據或版本舊就 FAIL，改跑 harness-read.py read。"""
    import subprocess as _sp
    if not seat:
        return []
    tool = WORK / ".bh/scripts/po/harness-read.py"
    if not tool.is_file():
        return []
    r = _sp.run(["python3", str(tool), "check", "--seat", seat], capture_output=True, text=True, timeout=30)
    if r.returncode != 0:
        return [{"clause": "HARNESS_RECEIPT", "expected": "Plan/harness-read.json revision＝current.json", "actual": (r.stdout or r.stderr).strip()[:200]}]
    return []


def queue_stall_gate(raw_text, seat):
    """PO-Heron r1689（GLOBAL R131L64「派給 Goose 的事超過一輪沒動，Heron 就自己接手做完」、R131L166 一條龍、R131L183 還差要有截止）：
    queue_topics 同一項連兩輪（兩份不同的 Machine 紀錄）都停在等同一個別席，括號裡又沒有還沒到的截止（HH:MM）或「接手／一條龍」，就 FAIL。
    輪次以回覆裡「Machine 紀錄：」的檔名區分；狀態存本席 Plan/queue-wait.json。"""
    import re as _re, json as _json, datetime as _dt
    mrec = _re.search(r"^Machine 紀錄：Work@[\w.-]+:(\S+)[ \t]*$", raw_text, _re.M)
    m = _re.search(r"^\s*[-*]?\s*(?:\*\*)?queue_topics(?:\*\*)?[：:]\s*(.+)$", raw_text, _re.M)
    if not mrec or not m or not seat:
        return []
    rid = Path(mrec.group(1)).name
    items, depth, cur = [], 0, ""
    for ch in m.group(1).strip():
        if ch in "（(":
            depth += 1
        elif ch in "）)":
            depth = max(0, depth - 1)
        if ch in "、；" and depth == 0:  # PO-Heron 12-13：分項也認「；」（School-Heron 17063c4d57c4）
            items.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        items.append(cur.strip())
    seat_re = _re.compile(r"[（(][^）)]*(?:等|卡在|依賴|回件)[^）)]*?([A-Za-z]+-(?:Heron|Goose|Finch))[^）)]*[）)]")
    now = _dt.datetime.now()
    waiting = {}
    for it in items:
        sm = seat_re.search(it)
        if not sm or sm.group(1) == seat:
            continue
        par = sm.group(0)
        if _re.search(r"接手|一條龍", par):
            continue
        future = False
        # PO-Heron 12-13（School-Heron 17063c4d57c4）：寫了 MM-DD HH:MM 就連日期一起比；只寫 HH:MM 才只比時分。
        for mo, dd, hh, mm in _re.findall(r"(?:(\d{1,2})-(\d{1,2})\s+)?(\d{1,2}):(\d{2})", par):
            if mo:
                try:
                    dl = _dt.datetime(now.year, int(mo), int(dd), int(hh), int(mm))
                except ValueError:
                    continue
                if dl < now - _dt.timedelta(days=180):
                    dl = dl.replace(year=now.year + 1)
                if dl > now:
                    future = True
            elif (int(hh), int(mm)) > (now.hour, now.minute):
                future = True
        if future:
            continue
        key = _re.split(r"[（(]", it, 1)[0].strip()[:40] + "→" + sm.group(1)
        waiting[key] = it
    dirs = list((WORK / ".bh/Thread").glob(f"*/{seat}/Plan"))
    if not dirs:
        return []
    sp = dirs[0] / "queue-wait.json"
    try:
        st = _json.loads(sp.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    new = {}
    bad = []
    for k, it in waiting.items():
        rounds = [r for r in st.get(k, []) if r != rid][-4:] + [rid]
        new[k] = rounds
        if len(rounds) >= 2:
            bad.append(it)
    try:
        if not CHECK_ONLY:
            sp.write_text(_json.dumps(new, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    except Exception:
        pass
    if bad:
        return [{"clause": "QUEUE_STALL_OTHER", "expected": "同一項連兩輪等同一別席又沒有還沒到的截止：本輪接手自己做，括號寫「接手」或新的截止（R131L64、R131L166、R131L183）", "actual": "、".join(bad)[:200]}]
    return []


def inbox_root_gate(seat, grace_min=15):
    """PO-Heron r1564：Arthur 2026-11-26 17:05「drfit:現在多席都沒有看Thread的習慣 或者說輪空讀Thread 我要一個report」。
    回覆送出前，本席 Thread 收件匣根目錄不能有 grace_min 分鐘前就到、還沒處理的信（讀完要移到 History／read）。"""
    if not seat:
        return []
    import worktime as wt
    from panel_inbox import LABELS, scan
    try:
        kind = wt.kind_of(seat)
    except (SystemExit, OSError, ValueError, KeyError) as exc:
        return [{"clause": "INBOX_SCAN", "expected": "讀到本席名冊", "actual": str(exc)}]
    groups, errors = scan(WORK / ".bh/Thread" / kind / seat, kind, seat, include_machine=False)
    diffs = [{"clause": "INBOX_SCAN", "expected": "讀到本席根目錄", "actual": error} for error in errors]
    cutoff = time.time() - grace_min * 60
    down = wt.peer_goose_down()
    led = wt.ledger_dispositions(seat, time.time() - 6 * 3600) if down else {}
    for group, clause in (("letter", "INBOX_ROOT"), ("action", "INBOX_ROOT"), ("doctor", "INBOX_ROOT"), ("review", "INBOX_REVIEW")):
        names = [row["name"] for row in groups[group] if row["mtime"] is None or row["mtime"] < cutoff]
        if down:  # R131L174（PO-Heron r1595）：node-a 斷線時帳本已記的信只提示
            names = [n for n in names if not str(led.get('letter:' + n, '')).startswith('done')]
        if names:
            diffs.append({"clause": clause, "expected": f"{LABELS[group]} 超過 {grace_min} 分鐘逐件核收",
                          "actual": f"{len(names)} 件：" + "、".join(sorted(names)[:5])})
    return diffs



def metab_table_gate(text):
    # R131L184（Arthur 2026-12-01 22:56「以後我要代謝 table」；12-02 00:2x「可以 這個table可以定型 之後讓其它llm也做」；PO-Heron r1632）：
    # 當輪有代謝動作（交付表有 MOVE／DELETE／MERGE，或 touch 行的已整合、實刪大於 0），Machine 要附六欄代謝表。
    moved = re.search(r"^\|[^\n]*\|\s*(MOVE|DELETE|MERGE)\s*\|", text, re.MULTILINE)
    t = re.search(r"已整合=(\d+)[^\n]*實刪=(\d+)", text)
    did = bool(moved) or bool(t and (int(t.group(1)) > 0 or int(t.group(2)) > 0))
    if not did:
        return []
    first_columns = ("對象", "怎麼代謝", "distill 出什麼", "整合了什麼", "拆分了什麼")
    last_columns = {"剩餘去哪", "剩餘部分去了哪裡"}
    for line in text.splitlines():
        header = line.strip()
        if not (header.startswith("|") and header.endswith("|")):
            continue
        columns = tuple(column.strip().strip("*").strip() for column in header[1:-1].split("|"))
        if len(columns) == 6 and columns[:5] == first_columns and columns[5] in last_columns:
            return []
    return [{"clause": "METAB_TABLE", "expected": "當輪有代謝就附六欄表：對象｜怎麼代謝｜distill 出什麼｜整合了什麼｜拆分了什麼｜剩餘去哪（R131L184）", "actual": "有代謝動作但沒有六欄表"}]



def wake_ledger_gate(seat, now=None, ledger_dir=None, window_min=55, text=None):
    """PO-Heron r1670（P&R-PO-Heron-429；Arthur 12-03 20:16「你說得出H跟G各自醒了幾次 再什麼時候嗎？」）：
    這一輪醒來要在醒來帳記一行。PO-Heron 12-03 20:30 起、其他席 12-04 00:00 起檢查。"""
    import datetime as _dt, json as _json
    now = now or _dt.datetime.now().astimezone()
    # r1671（PO-Goose 43ab23d94526）：綁本輪——以回覆抬頭「<ID>｜YYYY-MM-DD HH:MM｜」的時間為準，只認它之前 window_min 分鐘內、不晚於它 2 分鐘的那一筆
    if text:
        import re as _re
        _m = _re.search(r"｜\s*(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2})", text.lstrip().splitlines()[0] if text.strip() else "")
        if _m:
            try:
                now = _dt.datetime.fromisoformat(_m.group(1) + "T" + _m.group(2) + ":00+08:00")
            except Exception:
                pass
    start = _dt.datetime.fromisoformat("2026-12-03T20:30:00+08:00" if seat == "PO-Heron" else "2026-12-04T00:00:00+08:00")
    if now < start:
        return []
    d = Path(ledger_dir or (WORK / "Obsidian/BH/agent/wake-ledger"))
    hits = []
    for day in {now.strftime("%Y-%m-%d"), (now - _dt.timedelta(minutes=window_min)).strftime("%Y-%m-%d")}:
        # r1699：每台各寫 <日期>.<節點>.jsonl；同日所有檔（含舊日帳、Syncthing 衝突副本）都算
        for p in sorted(x for x in d.glob(day + "*.jsonl") if x.is_file()):
            for line in p.read_text(encoding="utf-8").splitlines():
                try:
                    r = _json.loads(line)
                except Exception:
                    continue
                if r.get("seat") == seat:
                    try:
                        _age = now - _dt.datetime.fromisoformat(r["started_at"])
                        if _dt.timedelta(minutes=-2) <= _age < _dt.timedelta(minutes=window_min):  # 55 分：排掉一小時前那一輪
                            hits.append(r)
                    except Exception:
                        pass
    if hits:
        return []
    return [{"clause": "WAKE_LEDGER", "expected": "本輪醒來在醒來帳記一行（wake-log.py add --seat %s --kind …；GLOBAL 醒來帳條）" % seat, "actual": "最近 %d 分鐘沒有 %s 的紀錄" % (window_min, seat)}]

# R131L192（Arthur 2026-12-06 21:09「你不要再繼續憑空想像了 cluade的問題就是死都不查 …還會出問題的都是要查的問題好嗎」、
# 21:10「所有BH中的llm都是」；協調者 21:13 補「還沒試就宣稱做不到」；PO-Heron r1700）：
# 回覆與回報卡裡的因果宣稱、「無法／連不上」宣稱，同一行要附證據（指令、座標、sha、出處）或標「推測／查不到」。
EVID_CLAIM = re.compile(
    r"(因為|由於|原因是|根因|導致|造成|所以才|是因|"
    r"無法|沒有權限|沒權限|連不上|連不到|打不開|開不了|做不到|不能(?:讀|寫|連|存取|開|跑|用)|不支援|讀不到|拿不到|進不去|權限不足)")
EVID_MARK = re.compile(
    r"(`[^`]+`|\b(?:rc|exit|returncode)\s*=\s*-?\d|[0-9a-f]{10,}|Work@|Obsidian\.\w+:|https?://|/[\w.-]+/[\w./-]+|"
    r"\bR131L\d+|\bMID\b|\bcmsg_|P&R-|"
    r"推測|待查|查不到|未驗證|沒驗證|假說|"
    r"\d{1,2}:\d{2}「|原話)")
# Study-Heron r0826（PO-Heron 24b66ef2bb3b 採用兩條提案）：
# (1) 「讀回／輸出／實測／證據／出處／指令／報錯／stderr」這些詞單獨不算證據，同一行要有能對的東西（指令或輸出原文、sha、座標、出處編號）；
# (2) 證據只有反引號片段時，至少一段要對得到本輪 Machine 紀錄（工具表或讀回），不然算沒附證據。
EVID_WEAK = re.compile(r"(出處|證據|讀回|實測|輸出|錯誤原文|錯誤：|報錯|stderr|指令|sha)")
EVID_TICK = re.compile(r"`([^`]+)`")
EVID_STRONG_NOT_TICK = re.compile(
    r"(\b(?:rc|exit|returncode)\s*=\s*-?\d|[0-9a-f]{10,}|Work@|Obsidian\.\w+:|https?://|/[\w.-]+/[\w./-]+|"
    r"\bR131L\d+|\bMID\b|\bcmsg_|P&R-|推測|待查|查不到|未驗證|沒驗證|假說|\d{1,2}:\d{2}「|原話)")


def machine_text_of(text):
    m = re.search(r"^Machine 紀錄：Work@[\w.-]+:(\S+)", text or "", re.MULTILINE)
    if not m:
        return None
    p = WORK / m.group(1)  # PO-Heron r1689 審：用本檔的 WORK，node-c、node-b 的 WORK_ROOT 不在 ~/Work
    try:
        return p.read_text(encoding="utf-8")
    except Exception:
        return None


def evidence_claim_gate(text, machine=None):
    bad, fence, inq = [], False, 0
    if text.lstrip().startswith("---"):  # r1692：卡的 YAML frontmatter（Arthur 回答框原文）不是本席的宣稱
        _parts = text.lstrip().split("\n---", 1)
        text = _parts[1] if len(_parts) > 1 else text
    _other = False  # PO-Heron 12-14：卡上「他席留言」段是別席寫的（GLOBAL R131L187 H 與 G 分開署名），不是本席的宣稱，跳過到下一個標題
    for line in text.splitlines():
        s = line.strip()
        if re.match(r"^#{1,6}\s", s):
            _other = bool(re.match(r"^#{2,6}\s*他席留言", s))
        if _other:
            continue
        # PO-Heron r1692：Arthur 原話的多行引文（「…」跨行）不是本席的宣稱，跳過
        was_inq = inq > 0
        inq = max(0, inq + s.count("「") - s.count("」"))
        if was_inq:
            continue
        s = re.sub(r"「[^」]*」", "「」", s)
        if s.startswith("```"):
            fence = not fence
            continue
        if fence or not s or re.match(r"^\|?\s*:?-{3,}", s) or s.startswith(">"):
            continue
        m = EVID_CLAIM.search(s)
        if not m:
            continue
        if EVID_STRONG_NOT_TICK.search(s):
            continue
        ticks = [t.strip() for t in EVID_TICK.findall(s) if t.strip()]
        if ticks:
            if machine is None or any(t in machine for t in ticks):
                continue
            bad.append({"clause": "EVIDENCE_UNTRACED",
                        "expected": "證據只有反引號片段時，至少一段要對得到本輪 Machine 紀錄（R131L192；PO-Heron 24b66ef2bb3b 採用）",
                        "actual": s[:160]})
            continue
        why = "只寫了「%s」這類詞，同一行沒有可對的東西" % EVID_WEAK.search(s).group(1) if EVID_WEAK.search(s) else ""
        bad.append({"clause": "EVIDENCE_CLAIM",
                    "expected": "因果／無法宣稱同一行附證據（指令與輸出、座標、sha、出處），或標「推測：…（怎麼驗證）」「查不到」（R131L192）" + ("；" + why if why else ""),
                    "actual": s[:160]})
    return bad[:8]


# r1701（R131L193；Arthur 2026-12-06 21:23「所以又沒在用bh-mem了?」）：記憶一律寫 bh.mem。
MEM_SIDE = re.compile(r"(專案記憶|project memory|/channel_private|channel_private/|MEMORY\.md|memory_write|memory_append|memory_str_replace|Claude ?記憶|Claude memory)", re.I)
MEM_WRITE = re.compile(r"(寫|存|記(?!憶)|搬|新增|更新|補|wrote|write|append|save)", re.I)
MEM_OK = re.compile(r"(bh\.mem|bh-mem|bh-memory|bh_mem|\b1000\d{6}\b|指標|pointer)", re.I)
CANON_QUOTE = re.compile(r"Arthur[^\n]{0,40}?\d{1,2}:\d{2}[^\n]{0,6}「")
CANON_OK = re.compile(r"(arthur-canon|bh\.mem\s*#?\d|\b1000\d{6}\b|bh-memory\.sh store|bh_mem)", re.I)


def memory_sink_gate(text):
    bad, fence = [], False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("```"):
            fence = not fence
            continue
        if fence or not s or s.startswith(">"):
            continue
        if MEM_SIDE.search(s) and MEM_WRITE.search(s) and not MEM_OK.search(s):
            bad.append({"clause": "MEMORY_SINK",
                        "expected": "記憶寫 bh.mem（bh-memory.sh store）並附 id；Claude 專案記憶只放指標（R131L193）",
                        "actual": s[:160]})
    if CANON_QUOTE.search(text) and not CANON_OK.search(text):
        bad.append({"clause": "ARTHUR_CANON_UNSTORED",
                    "expected": "引用 Arthur 原話（時間＋「」）的回覆要附 arthur-canon 的 bh.mem id（R131L19 當輪固化、R131L193）",
                    "actual": CANON_QUOTE.search(text).group(0)[:120]})
    return bad[:8]


# r1705（R131L111；drift 1–9 BP，Arthur 12-06 14:14「那你做錯時該怎麼做」）：承認錯誤或宣告部分完成的 return 必附 P&R。
ADMIT = re.compile(r"(承認智力有問題|做錯了|我做錯|本席做錯|錯在|沒照規矩|沒照 ?GLOBAL|是我的錯|\(3\)|（3）|部分完成|\(2\)|（2）)")
PNR_REF = re.compile(r"((?:P&R|PRR)-[A-Za-z]+-[A-Za-z]+-\d+|(?:P&R|PRR)-[A-Za-z-]+-\d+)")
PNR_TABLE = re.compile(r"^\|\s*層\s*\|", re.M)


def admit_without_pr_gate(text):
    head = "\n".join(re.sub(r"「[^」]*」", "", l) for l in text.splitlines()[:40] if not l.lstrip().startswith(">"))  # 引用原話不算
    m = ADMIT.search(head)
    if not m:
        return []
    if PNR_REF.search(text) or (PNR_TABLE.search(text) and re.search(r"Loss", text)):
        return []
    return [{"clause": "ADMIT_WITHOUT_PNR",
             "expected": "結論宣告（2）部分完成或（3）承認錯誤時，同一則附 P&R：寫 P&R-<席>-n 編號，或附 Loss＋層表（R131L111）",
             "actual": m.group(0) + "｜全文沒有 P&R 編號或層表"}]


def own_card_pending_gate(seat):
    """OWN_CARD_PENDING（PO-Heron r1677；Arthur 2026-12-07 01:45「你錯哪了」、01:54、01:59、02:04「還是有錯」×2：
    本席寫的 report卷｜BH（Processed＋LGTM＋兩則回答）與 討論卷｜BH（I&A＋三則回答）00:26 起留在 processing，五則回覆都沒處理）。
    GLOBAL R131L31／R131L27：寫卡席每輪查 writer／executor＝本席、欄∈{Processed, Issue&&Agenda, Arthur 已回} 的卡，當輪處理；
    管理 PO 後備。卡換欄 15 分鐘後還在這三欄＝本輪沒收，回覆不放行；管理 PO＝本席的卡 60 分鐘後還在＝後備沒收。"""
    import time
    out = []
    lanes = ("Processed", "Issue&&Agenda", "Arthur 已回")
    now = time.time()
    for d in (WORK / "Obsidian/Main/scrumban/processing", WORK / "Obsidian/Main/human/hot"):
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.md")):
            try:
                t = f.read_text(encoding="utf-8")
            except Exception:
                continue
            if not t.startswith("---"):
                continue
            fm = t.split("\n---", 1)[0]
            def val(k):
                m = re.search(r"^" + re.escape(k) + r":\s*\"?([^\"\n]*)\"?\s*$", fm, re.M)
                return m.group(1).strip() if m else ""
            lane, writer, executor, mgr = val("欄"), val("writer"), val("executor"), val("管理 PO")
            if lane not in lanes:
                continue
            age = (now - f.stat().st_mtime) / 60
            if seat in (writer, executor) and age > 15:
                out.append({"clause": "OWN_CARD_PENDING", "expected": "本席寫的卡進 Processed／I&A 後當輪處理（GLOBAL R131L31、R131L27）", "actual": f"{f.parent.name}/{f.name}｜欄={lane}｜{int(age)} 分鐘沒動"})
            elif mgr == seat and age > 60:
                out.append({"clause": "OWN_CARD_PENDING", "expected": "管理 PO 後備收卡（GLOBAL R131L27 (c)）", "actual": f"{f.parent.name}/{f.name}｜writer={writer}｜欄={lane}｜{int(age)} 分鐘沒動"})
    return out


def arthur_address_gate(text):
    """r1686（School-Heron reverse 3e42303、GLOBAL R131L107）：每則給 Arthur 的回覆至少直接稱呼一次 Arthur。"""
    body = "\n".join(l for l in text.splitlines() if not l.strip().startswith(("- **arthur.watch", "arthur.watch")))
    if "Arthur" in body:
        return []
    return [{"clause": "ARTHUR_ADDRESS", "expected": "回覆裡至少直接稱呼一次 Arthur（R131L107）", "actual": "全文沒有 Arthur"}]


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: return-lint.py <reply.md>")
    contract = _read_return_structure(WORK / "Obsidian/BH/Harness/RETURN-STRUCTURE.md")
    text = Path(sys.argv[1]).read_text(encoding="utf-8")
    raw_text = text
    # v12（Arthur 2026-11-30 09:15 WB，PO-Heron r1592）：Machine 在本席紀錄檔，回覆只留「Machine 紀錄：」一行；
    # 讀該檔放回抬頭之下，其餘閘照舊驗。
    pre = []
    if re.search(r"^> Machine 模式：檔案", (WORK / "Obsidian/BH/Harness/RETURN-STRUCTURE.md").read_text(encoding="utf-8"), re.MULTILINE):
        mrec = re.search(r"^Machine 紀錄：Work@[\w.-]+:(\S+)[ \t]*$", text, re.MULTILINE)
        if re.search(r"^##\s*Machine\s*$", text, re.MULTILINE):
            pre.append({"clause": "MACHINE_IN_CHAT", "expected": "v12：chat 只留「Machine 紀錄：<座標>」一行", "actual": "回覆裡有 ## Machine"})
        mp = (WORK / mrec.group(1)) if mrec else None
        if not mp or not mp.is_file():
            pre.append({"clause": "MACHINE_RECORD", "expected": "Machine 紀錄：Work@<節點>:<存在的檔>", "actual": mrec.group(0) if mrec else None})
        else:
            text = text[:mrec.start()] + mp.read_text(encoding="utf-8").strip() + "\n" + text[mrec.end():]
    # RETURN-STRUCTURE〈非 PO 的 Goose return〉：非 PO 席採共用 Endstate 七欄（前七欄）；PO 十欄。
    # School-Goose-1 cry 2026-11-18：非 PO 回件被要求十欄。非 PO 席七欄或十欄都收。
    first = text.lstrip().splitlines()[0] if text.strip() else ""
    seat = first.split("｜")[0].strip().lstrip("#").strip()
    if not seat.startswith("PO-"):
        contract = dict(contract, non_po=True)
        body = text.split("Endstate")[-1]
        tail3 = contract["endstate_fields"][7:]
        if not any(re.search(r"^\s*(?:[-*]\s+)?(?:\*\*)?" + re.escape(f) + r"(?:\*\*)?[：:]", body, re.MULTILINE) for f in tail3):
            contract = dict(contract, endstate_fields=contract["endstate_fields"][:7])
    import panel_attempt
    panel_state = Path.home() / ".local/state/bh/panel"
    own_head = panel_attempt.head_key(panel_state, seat) if os.environ.get("BH_SEAT") == seat else None
    diffs = pre + _layout_diffs(text, contract)
    if contract.get("card_mode"):
        # v11：結論、p&r、Grill 在卡上；權限字眼與 P&R sensor 改查卡。
        if NO_CARD_LINE.search(text):
            # v12.2（PO-Heron r1664；Arthur 2026-12-03 雙 instruction 討論卷 reportcard「對」，Study-Heron 7d0ea16de6bd 轉）：
            # 沒有新事實要 Arthur 看的回覆寫「回報卡：無」，不附卡。
            reading = ""
        else:
            cpath, card = report_card(text)
            diffs += report_card_gate(cpath, card)
            reading = card if cpath is not None else ""
    else:
        reading = text
        if seat.startswith("PO-"):
            diffs += grill_card_gate(text)
    diffs += auth_deferred_gate(reading)
    diffs += hot_watch_gate(text, seat)
    diffs += pr_sensor_gate(reading, seat)
    diffs += next_wake_gate(text, seat)
    diffs += blocked_loom_gate(text)
    diffs += blocked_misuse_gate(text + "\n" + reading, seat)
    diffs += card_lint_gate(seat)
    diffs += blocked_ledger_gate(text, seat)
    diffs += report_card_fresh_gate(text, seat)
    diffs += wake_ledger_gate(seat, text=text)
    diffs += action_card_gate(text, seat)
    diffs += pr_action_card_gate(text)
    diffs += hot_link_only_gate(seat)
    diffs += queue_dfs_gate(text)
    diffs += queue_stall_gate(raw_text, seat)
    diffs += disable_field_gate(raw_text, seat)
    diffs += harness_receipt_gate(seat)
    diffs += arthur_address_gate(text)
    diffs += metab_table_gate(text)
    _mach = machine_text_of(raw_text)  # PO-Heron r1689 審：text 已把「Machine 紀錄：」那行換成檔案內容，要用原文找檔
    diffs += evidence_claim_gate(reading if reading is not text else text, _mach)
    diffs += memory_sink_gate(reading if reading is not text else text)
    diffs += admit_without_pr_gate(text)
    if reading is not text:
        diffs += evidence_claim_gate(text, _mach)
    diffs += inbox_root_gate(seat)
    diffs += own_card_pending_gate(seat)
    # PO-Heron r1595（Portal-Heron e773d3dd61d0；Arthur 11-30 10:5x「drift:fallbackchain呢」）：被擋後不把動作推回給 Arthur
    # r1654：只擋 (a1)；安全類 (a2) 本來就交 Arthur 本人，(a1) 的最終 fallback 也是 Arthur 親做（Arthur 12-02 23:33）
    for m in re.finditer(r'在[^。\n]{0,6}(對話|chat)[^。\n]{0,4}說[^。\n]{0,4}或[^。\n]{0,4}自己跑|請你?自己跑', text):
        ctx = text[max(0, m.start() - 120):m.end() + 120]
        if blocked_kind(ctx) == "a2" or re.search(r"最終 ?fallback", ctx):
            continue
        diffs.append({'clause': 'BLOCKED_HANDOFF_PHRASE', 'expected': '需要審核被擋時先打 blocked loom，Arthur 親做是最終 fallback（GLOBAL〈六〉(a1)）', 'actual': m.group(0)})
    if diffs and not CHECK_ONLY:
        panel_attempt.record(panel_state, seat, own_head, "return-lint", [d["clause"] for d in diffs])
    if not diffs:
        diffs = panel_gate(text, raw_text)
        if any(d.get("clause") == "ROOT_RETURN" for d in diffs) and not CHECK_ONLY:
            panel_attempt.record(panel_state, seat, own_head, "return-lint", ["ROOT_RETURN"])
    for d in diffs:
        print(json.dumps(d, ensure_ascii=False))
    if not diffs:
        if not CHECK_ONLY:
            mark_ledger_reported()
    print("RETURN_LINT", "PASS" if not diffs else f"FAIL {len(diffs)}", contract["version"])
    return 0 if not diffs else 1


if __name__ == "__main__":
    raise SystemExit(main())
