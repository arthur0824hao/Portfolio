#!/usr/bin/env python3
"""card-lint — Human 卡寫完後的機器檢查（PO-Heron r1523，2026-11-24）。

來源：Arthur 2026-11-24 17:33 WB「drift:寫完卡要自動化lint:你多次誤用plugin」；16:32「metabind 裡面不要放這種長文
分開放 選擇 A B  A跟B是什麼在上面寫」；16:21「結構是 latest  狀態/目前   history」。

規則（一條一個 clause）：
  CARD_EMBED_MODULE   不可用 meta-bind-embed 嵌 System/卡片模組（嵌入後 multiSelect 變成 inline，Meta Bind 報 MB_PARSING）
  CARD_INLINE_MULTI   multiSelect 只能寫在 ```meta-bind 區塊裡，不能寫成行內 `INPUT[multiSelect…]`
  CARD_STATUS_COUNT   「## 回答」（舊名「## 狀態」）只能有一段
  CARD_ROOT           提到 ROOT-<席>-n 的卡，最新要有「**根問題**：…｜還差：…」；還差非「無」不得宣告 (1)
  CARD_RESULT_EMPTY_CHOICES 純知會 result 卡的回答區不放未定義代號
  CARD_CHOICE_CODE    frontmatter 的「選擇」只放代號（A、B、是、否…，每個不超過 3 個字）
  CARD_ASK_PRECHECK   要 Arthur 選或決定時「最新」寫「已查：」（r1654，P&R-PO-Heron-388）
  CARD_ASK_GATE       要 Arthur 選或決定時「最新」寫「gate：」五類之一（GLOBAL 86 R131L72；Arthur 12-06 05:04）
  CARD_INPUT_BARE     回答框 INPUT[…] 要包在 ```meta-bind 圍欄裡（Arthur 12-07 03:12）
  CARD_NOISE          卡上不放已完成、不用回、舊版、過程說明；被擋 loom 卡只列還在等放行的包（Arthur 12-06 12:15）
  CARD_ITEM_GATE／CARD_ITEM_CANON／CARD_ITEM_TRIED 〈要你做什麼〉每條自帶 gate、已查原話、要他親手附已試（P&R-PO-Finch-5）
  CARD_GATE_HANDS 「要他親手」只用在被擋 loom 也做不了的最終 fallback（GLOBAL R131L72，bh.mem 1000008270）
  CARD_ASK_OWNER      要 Arthur 選或決定時「最新」寫「Harness 有沒有寫誰做：」，寫「有」就擋（PO-Heron r1692）
  CARD_ORDER          段落順序：最新 → 目前 → 回答 → 歷史（r1655：Arthur 2026-12-03 02:49／02:53 Study-Heron chat「最新(新進來的)／目前(之前的 有更動要我看的=residual)／回答(就是回答區與狀態)／歷史(之前的 沒有新的我不需要看)」（Study-Heron 6af813d8231d 轉；PO-Heron r1655））
  CARD_BP_METHOD_COORD drift BP 層表「更新方法」要有 BH 座標與行號（r1554）
  CARD_SLIDES_AUTO    hot 裡的投影片（role: slides）本文不能有 data-bh-auto="1"（轉檔配的講稿；School-Heron P14，PO-Heron 12-13）
  CARD_DRIFT_TWO_PO   drift BP 卡進 hot Ready 前兩位 PO 都要在「已審核」留章（Arthur 12-08 前；PO-Heron 12-10）
  CARD_OTHER_RESIDUE  清空的「其他」不得掛縮排殘行（r1554）
  CARD_DISCUSS_MERGE  討論卷不另開「本輪」「你問的」小段（r1560）
  CARD_TRAIN_REPORT   有「### 訓練過程」的卡：表、五列、疊圖、判讀、下一步（r1566）
  CARD_APPROVE_FORMAT 認可卷每個實驗段要有 L2＋L1 兩張架構圖、L2 想法與目標、L1 作法（變種寫不同處）、認可.e<n>（r1554）
  CARD_ANSWERED_STILL_OPEN Arthur 答過（選擇有值，或欄在 Processed／Arthur 已回／Accepted）的卡，「最新」「目前」不再留同一題的 A／B 問句（r1674）
  CARD_DEFER_SELF     「最新」「目前」寫「下一輪／之後再…」，同一行要寫卡在哪個外部條件；本席能做的當輪做（r1674）
  CARD_WALL_OF_TEXT   「最新」「目前」裡單段（不含表、條列、程式碼）超過 160 字就拆段（r1675，Arthur 12-04 00:18）
  CARD_TOPIC_NO_ANSWER_ZONE 討論卷／plan卷「最新」「目前」裡每個 ### 題，結尾要有回答框 INPUT[…]（r1675，Arthur 12-04 00:32 drift）
  CARD_TOPIC_NO_PREAMBLE    同上每個 ### 題，開頭先寫「這題要決定」（議程）與「怎麼走到這裡」（前因後果）（r1675，Arthur 12-04 00:32 adjust）
  CARD_KIND           卡的「分類」＝handoff 六類（notice／request／action／decision／result／incident）；卷的 kind＝卷種（Arthur 12-07 16:07，bh.mem 1000008287）
  CARD_DUP_INCIDENT   hot 裡任兩張卡的工作包去掉括號裡的時間後相同 → 同一件事開了兩張（PO-Heron 12-08 08:48；Arthur 12-08 08:47，bh.mem 1000008294）
用法：
  card-lint.py <卡片.md> [...]          檢查指定的卡
  card-lint.py --writer <席位> [--hours 24]   檢查 Obsidian.Main human/ 下該席位最近改過的卡
回傳：每個問題一行 JSON；全部通過 exit 0。
"""
import json, os, re, sys, time
from pathlib import Path

WORK = Path(os.environ.get('WORK_ROOT') or os.path.expanduser('~/Work'))
ANSWER_QUOTE = re.compile(r'「([^」]*)」|“([^”]*)”|"([^"\n]*)"')
PRR_COLS = ['這層怎麼讓錯誤一定會出現', '更新方法', '這方法怎麼避免錯誤再次出現', 'current related']
PRR_FIVE_HEADER = ['層', *PRR_COLS]
PRR_HEADER = ['Problem', *PRR_COLS, '未來與隱患']
PRR_SIX_RECONCILED_AT = '2026-12-07 14:50'
PRR_PREVIOUS_HEADERS = {
    tuple(PRR_FIVE_HEADER),
    tuple(['Problem', *PRR_COLS]),
    tuple(['Problem', *PRR_COLS, '未來與隱患']),
    tuple(['層', *PRR_COLS, '未來與隱患']),
    tuple(['層', *PRR_COLS[:3], '狀態／讀回', '風險與隱患', '建議與延伸']),
}
HUMAN = WORK / 'Obsidian/Main/human'


def _prr_cells(row):
    return [cell.strip() for cell in re.split(r'(?<!\\)\|', row.strip().strip('|'))]


def _prr_items(cell):
    return [item.strip() for item in re.split(r'<br\s*/?>', cell, flags=re.I) if item.strip()]


def _lint_prr_graph(rows, add):
    """Require each named branch to resolve and reach a declared terminal."""
    coord = r"Work@[\w.-]+:\S|Obsidian\.\w+:\S|OB:\S|Harness:\S|體外："
    refs = r"→\s*(P\d+)\b"
    edges = {}
    terminals = set()
    for row in rows:
        cells = _prr_cells(row)
        label = cells[0] if cells else ''
        match = re.match(r'^(P\d+)\b', label)
        if len(cells) != len(PRR_FIVE_HEADER) or not match or match[1] in edges:
            add('CARD_PRR_RECURSE', '每列需有唯一 P<n> 與五欄', label[:45])
            continue
        node = match[1]
        edges[node] = set()
        reason, method, related = cells[1], cells[2], cells[4]
        if not re.search(coord, method):
            add('CARD_PRR_COORD', '更新方法附 BH 座標並指出改動', label[:45])
        for index in (1, 2, 4):
            cell = cells[index]
            if len(cell) > 80 and len(_prr_items(cell)) < 2 and re.search(r'；|，再|，然後|。.', cell):
                add('CARD_PRR_BR', '多項內容用 <br> 分行', f'{node} 第{index + 1}欄')
        for item in _prr_items(reason) or ['']:
            destinations = re.findall(refs, item)
            if destinations:
                edges[node].update(destinations)
            elif re.match(r'^到底[：:]\s*\S', item):
                terminals.add(node)
            else:
                add('CARD_PRR_RECURSE', '每項原因用 → P<n> 接到另一列，末端寫「到底：」及證據', f'{node} {item[:40]}')
        if related not in ('無', '沒有'):
            for item in _prr_items(related) or ['']:
                destinations = re.findall(refs, item)
                if not destinations:
                    add('CARD_PRR_RECURSE', '每項 current related 都要用 → P<n> 接到另一列', f'{node} {item[:40]}')
                if not re.search(coord, item) and not re.fullmatch(r'→\s*P\d+', item):
                    add('CARD_PRR_COORD', '每項 current related 附 BH 座標，或直接指到含座標的一列', f'{node} {item[:40]}')
                edges[node].update(destinations)
    if not edges:
        add('CARD_PRR_RECURSE', 'PRR 層表至少要有一列', '沒有分支')
        return
    for node, targets in edges.items():
        for target in sorted(targets - edges.keys()):
            add('CARD_PRR_RECURSE', '引用的分支必須有自己的列', f'{node} → {target}')
        if node in targets:
            add('CARD_PRR_RECURSE', '每項原因與相關處接到另一列', f'{node} → {node}')
    reaches_terminal = set(terminals)
    while True:
        resolved = reaches_terminal | {node for node, targets in edges.items() if targets & reaches_terminal}
        if resolved == reaches_terminal:
            break
        reaches_terminal = resolved
    for node in sorted(edges.keys() - reaches_terminal):
        add('CARD_PRR_RECURSE', '分支須追到有證據的末端，檢查斷線或循環', node)


def _lint_prr_tree(rows, add, header=PRR_HEADER):
    """Check question-to-node links, tree shape and declared solution evidence."""
    coord = r"Work@[\w.-]+:\S|Obsidian\.\w+:\S|OB:\S|Harness:\S|體外："
    label_pattern = r'^(P[1-9]\d*)\s+(原始問題|子問題|Reason|Related|Solution)(?=\s|[（(:：]|$)'
    edge_pattern = r'[^？?→]+[？?]\s*→\s*(P[1-9]\d*)'
    nodes = {}
    children = {}
    parents = {}
    open_nodes = set()

    for row in rows:
        cells = _prr_cells(row)
        label = cells[0] if cells else ''
        match = re.match(label_pattern, label)
        if len(cells) != len(header) or not match or match[1] in nodes:
            add('CARD_PRR_TREE', '每列需有唯一編號、節點類型和對應表頭的欄位', label[:50])
            continue
        node, kind = match.groups()
        nodes[node] = cells
        children[node] = []
        for index in (1, *range(4, len(header))):
            cell = cells[index]
            if cell in ('無', '沒有'):
                continue
            for item in _prr_items(cell) or ['']:
                edge = re.fullmatch(edge_pattern, item)
                if edge:
                    child = edge[1]
                    children[node].append(child)
                    parents.setdefault(child, []).append(node)
                else:
                    add('CARD_PRR_TREE', '每條 edge 寫成對本列的質疑「問句？ → P<n>」，用 <br> 分行', f'{node} {item[:45]}')
        method, verification = cells[2:4]
        verified = re.match(r'^驗收[：:]\s*\S', verification) and re.search(coord, verification)
        if kind == 'Solution':
            if children[node]:
                add('CARD_PRR_SOLUTION', 'Solution 必須是葉節點', node)
            if not re.search(coord, method) or not verified or re.match(r'^(?:未解|候選|提案)', method):
                add('CARD_PRR_SOLUTION', 'Solution 寫實際改動與座標，並以「驗收：」附真實入口的讀回證據', node)
        elif not children[node]:
            open_nodes.add(node)
            if not re.match(r'^未解[：:]\s*\S', method):
                add('CARD_PRR_SOLUTION', '仍未通往 Solution 的分支標「未解：」及具體欠項', node)
        if not method:
            add('CARD_PRR_TREE', '更新方法欄記錄實際處置或目前欠項', node)

    roots = [node for node, cells in nodes.items() if re.match(r'^P[1-9]\d*\s+原始問題', cells[0])]
    if roots != ['P1'] or next(iter(nodes), None) != 'P1':
        add('CARD_PRR_TREE', '第一列必須是唯一的 P1 原始問題', ','.join(roots))
    for node, incoming in parents.items():
        if node not in nodes:
            add('CARD_PRR_TREE', '質疑所指的 child 必須有一列', f'{incoming[0]} → {node}')
    for node in nodes:
        incoming = parents.get(node, [])
        if len(incoming) != (0 if node == 'P1' else 1):
            add('CARD_PRR_TREE', 'P1 無 parent，其餘每列只有一條 incoming edge', f'{node} ← {",".join(incoming)}')

    visited = set()
    pending = ['P1'] if 'P1' in nodes else []
    while pending:
        node = pending.pop()
        if node in visited:
            add('CARD_PRR_TREE', '質疑不能形成循環或重複連入同一節點', node)
            continue
        visited.add(node)
        pending.extend(child for child in children[node] if child in nodes)
    for node in sorted(nodes.keys() - visited):
        add('CARD_PRR_TREE', '每個分支都要能從 P1 追到', node)

    if 'P1' in nodes:
        method, verification = nodes['P1'][2:4]
        if re.match(r'^已解[：:]', method):
            if open_nodes:
                add('CARD_PRR_SOLUTION', '仍有未解分支，根問題保持開放', ','.join(sorted(open_nodes)))
            if not re.match(r'^驗收[：:]\s*\S', verification) or not re.search(coord, verification):
                add('CARD_PRR_SOLUTION', '宣告根問題已解時附根驗收讀回及座標', 'P1')


def _lint_prr_rows(rows, add, updated, header):
    """Validate modern trees and keep historical PRR shapes readable."""
    timestamp = str(updated or '').replace('T', ' ', 1)[:16]
    historical = '2026-01-01' <= timestamp < PRR_SIX_RECONCILED_AT
    is_tree = any(re.match(r'^\|\s*P1\s+原始問題', row) for row in rows)
    if header == PRR_FIVE_HEADER and historical and not is_tree:
        _lint_prr_graph(rows, add)
    elif is_tree or not historical:
        _lint_prr_tree(rows, add, header)


def _frontmatter(text):
    if not text.startswith('---\n'):
        return {}, text
    end = text.find('\n---\n', 4)
    if end < 0:
        return {}, text
    try:
        import yaml
        fm = yaml.safe_load(text[4:end]) or {}
    except Exception:
        fm = {}
    return fm, text[end + 5:]


def _strip_fences(body):
    """移除 ``` 區塊內容（保留標記行），用來判斷行內語法。"""
    out, inside = [], False
    for line in body.split('\n'):
        if line.startswith('```'):
            inside = not inside
            out.append(line)
            continue
        out.append('' if inside else line)
    return '\n'.join(out)


ARTHUR_GATE = re.compile(r'gate[：:]\s*(不可逆|付費|(?:他持有的)?新憑證|對外入口|主觀驗收|要他親手)')


def _lint_result_choices(p, fm, body, add):
    """8480a8e2a81e: opt-in FYI cards only. Inspect rendered choices, not saved answers."""
    if (fm.get('分類') != 'result' or fm.get('role') in ('slides', 'volume') or
            fm.get('常駐') or re.match(r'^[^｜/]*卷｜', p.name) or
            any(part in ('archive', 'accepted', 'cold', 'slides', '卷') for part in p.parts) or
            fm.get('欄') not in (None, 'Ready', 'Active') or fm.get('選擇') or fm.get('其他')):
        return
    # Ignore comments and examples, including nested triple fences in a longer fence.
    section, fence, live = '', '', False
    prose, controls, block = [], [], []
    for line in re.sub(r'<!--.*?-->|%%.*?%%', '', body, flags=re.S).splitlines():
        if fence:
            if re.fullmatch(r' {0,3}' + fence[0] + '{' + str(len(fence)) + r',}\s*', line):
                if live:
                    controls.append('\n'.join(block))
                fence = ''
            elif live:
                block.append(line)
            continue
        start = re.match(r'^ {0,3}(' + chr(96) + r'{3,}|~{3,})(.*)$', line)
        if start:
            fence, tag = start.groups()
            live = section == '回答' and tag.strip() == 'meta-bind'
            block = []
        elif re.match(r'^##\s+', line):
            section = line[2:].strip()
            if section.startswith(('歷史', '先前')):
                break
        elif line.strip() and not line.startswith('# '):
            prose.append(line.strip())
    if not prose or prose[0] not in ('要你做：無（純知會）', '要你做：無（純知會）。'):
        return
    visible = '\n'.join(prose)
    undefined = []
    for block in controls:
        # Only simple unlabeled options on the standard answer field. A second
        # argument is a visible label. Leave custom controls to their owner.
        for match in re.finditer(r'(?m)^\s*INPUT\[(?:multiSelect|inlineSelect|select)\(([^][]*)\)\s*:\s*選擇\]\s*$', block):
            for code in re.findall(r'(?<!\w)option\(\s*([A-D是否])\s*\)', match[1]):
                if code in ('是', '否') and re.search(r'是否|[?？]|是[／/、]否', visible):
                    continue
                if re.search(r'(?<![a-zA-Z0-9])' + code + r'(?:\*\*)?\s*(?:[：:、.．)）|＝=–—-]\s*|\s+)\S', visible):
                    continue
                if code not in undefined:
                    undefined.append(code)
    if undefined:
        add('CARD_RESULT_EMPTY_CHOICES', '純知會卡保留 LGTM 與意見框。有決策請逐項說明選項。', '回答區未定義：' + '、'.join(undefined))


def lint_card(path):
    p = Path(path)
    text = p.read_text(encoding='utf-8')
    fm, body = _frontmatter(text)
    name = str(p).split('human/')[-1]
    bad = []

    def add(clause, expected, actual):
        bad.append({'clause': clause, 'card': name, 'expected': expected, 'actual': actual})

    # 投影片（role: slides）不是卡也不是卷，卡種／版面條文不適用；deck nerve 也只對卷跑 card-lint（PO-Heron 12-10 02:1x）
    if str(fm.get('role', '')).strip() == 'slides':
        # PO-Heron 12-13（School-Heron drift BP P14，998327e3557e）：轉檔程式配的講稿（差分帶 data-bh-auto="1"）不能進 hot，不管哪一席、用哪支程式寫的
        import runpy
        helper = Path(__file__).resolve().parents[3] / 'plugins/bh-engine.obsidian-slide/beats.py'
        _auto = runpy.run_path(str(helper))['count_auto'](body)
        if _auto and 'human/hot/' in str(p).replace(os.sep, '/'):
            add('CARD_SLIDES_AUTO', 'hot 裡的投影片講稿要是人寫的；轉檔配的講稿只能放 .bh/TEMP 看排版（投影片製作標準第 7 行）', f'{_auto} 個差分帶 data-bh-auto="1"')
        return bad
    if re.search(r'```meta-bind-embed\s*\n\s*\[\[System/卡片模組/', body):
        add('CARD_EMBED_MODULE', '不嵌 System/卡片模組；狀態區塊交給 scrumban_mirror', 'meta-bind-embed 卡片模組')
    outside = _strip_fences(body)
    if re.search(r'`INPUT\[multiSelect', outside):
        add('CARD_INLINE_MULTI', 'multiSelect 寫在 ```meta-bind 區塊', '行內 `INPUT[multiSelect…]`')
    if re.search(r'(?m)^\s*INPUT\[', outside):  # Study-Heron 12-07 03:18；Arthur 12-07 03:12「drift:metabind 語法錯誤」
        add('CARD_INPUT_BARE', '回答框寫在 ```meta-bind 圍欄裡；圍欄外裸寫的 INPUT[…] 在 Obsidian 會顯示語法錯誤', '圍欄外有裸寫的 INPUT[…]')
    n_status = len(re.findall(r'^## (回答|狀態)[ \t]*$', outside, flags=re.M))
    if n_status > 1:
        add('CARD_STATUS_COUNT', '「## 回答」一段', f'{n_status} 段')
    _lint_result_choices(p, fm, body, add)
    sel = fm.get('選擇') or []
    if isinstance(sel, str):
        sel = [sel]
    # R131L178：Arthur 選 LGTM 就是認可（School-Heron e8f1fc19b555 報衝突，PO-Heron r1610 放行）
    long_ = [str(v) for v in sel if len(str(v)) > 3 and str(v) != 'LGTM']
    if long_:
        add('CARD_CHOICE_CODE', '選擇只放代號（≤3 字）', '；'.join(v[:20] for v in long_))
    # PO-Heron r1654（P&R-PO-Heron-388；GLOBAL 86 R131L72＋12-03「已查：」）：卡上要 Arthur 選或決定時，同一處要標 gate、寫「已查：」
    mz = re.search(r'^## 最新.*?(?=^## (?!#)|\Z)', body, flags=re.M | re.S)
    latest = mz.group(0) if mz else ''
    # r1655（Study-Heron 07ea63c65df4 誤判回報）：「」引號裡引用的舊句不算本卡在問 Arthur
    latest_q = re.sub(r'「[^」]*」', '', latest)
    asks = (re.search(r'(^|[\s（(、])A\s*[＝=：:]', latest_q) and re.search(r'(^|[\s（(、])B\s*[＝=：:]', latest_q)) or re.search(r'請你?(選|決定|裁示|拍板)|要你(選|決定)', latest_q)
    # School-Heron 12-13（drift BP｜第一反應是問 Arthur（12-13 02-40）；Arthur 12-13 02:29「為什麼你的第一反應總是向我索取 不是自主尋找?」）：
    # 問事實（日期、星期、範圍）不帶 A＝／B＝ 也不寫「請你選」，而且常寫在「## 目前」，舊偵測只看最新的選項句、兩處都抓不到。
    # 最新＋目前裡出現「…？寫在『其他』」、引號外的「告訴我」，或條列裡對 Arthur 的「星期幾／哪天／是不是／要不要／你…還是…？」、「12/14 還是 12/21？」（研究問句「A 還是 B？」不算），也算在問 Arthur；已查、gate 在最新或目前寫都算。
    _mc = re.search(r'^## 目前.*?(?=^## (?!#)|\Z)', body, flags=re.M | re.S)
    ask_text = latest + ('\n' + _mc.group(0) if _mc else '')
    ask_text_q = re.sub(r'(?m)^\s*>.*$', '', re.sub(r'「[^」]*」', '', ask_text))  # 引號與 > 引文裡的舊句不算
    fact_ask = re.search(r'[？?]\**\s*[^\n]{0,4}(?:寫在|填在|回在)「其他」', ask_text) or re.search(r'告訴我(?!們)', ask_text_q) or re.search(r'(?m)^\s*(?:\d+\.|[-*])\s+[^\n]{0,80}(?:星期幾|幾號|哪一天|哪天|是不是|要不要|你[^\n]{0,40}還是|還是[^\n]{0,40}你|\d{1,2}/\d{1,2}[^\n]{0,20}還是|還是另有)[^\n]{0,40}[？?]', ask_text_q)
    asks = asks or fact_ask
    # 討論卷／plan卷：「## 還開著的題」每一題（### 開頭、有討論框）都要「已查：」——Study-Heron plan卷第 11 題回歸用例
    # r1655：四段版面裡「還開著的題」可以是 ## 或 ###（放在目前／回答底下），題目再降一級
    mo = re.search(r'^(#{2,3}) 還開著的題.*?(?=^#{1,%d} (?!#)|\Z)' % 3, body, flags=re.M | re.S)
    if mo:
        lv = len(mo.group(1)) + 1
        for blk in re.split(r'(?m)^(?=%s )' % ('#' * lv), mo.group(0))[1:]:
            if re.search(r'INPUT\[[^\]]*:討論\.', blk) and '已查：' not in blk:
                add('CARD_ASK_PRECHECK', '還開著的每一題寫「已查：」Harness 檔與行號、bh.mem 查詢詞；查到 Arthur 已定案就不成題（GLOBAL 86）', blk.splitlines()[0][:40])
    if asks and not re.search(r'作答\.', body):
        if '已查：' not in ask_text:
            add('CARD_ASK_PRECHECK', '要 Arthur 選或決定的卡，「最新」寫「已查：」Harness 檔與行號、bh.mem 查詢詞（GLOBAL 86）', latest[:40].replace('\n', ' '))
        if not ARTHUR_GATE.search(ask_text):
            add('CARD_ASK_GATE', '要 Arthur 選或決定的卡，「最新」寫「gate：」五類之一（不可逆／付費／他持有的新憑證或對外入口／主觀驗收／要他親手）；五類都不是就別問，先斬後奏（Arthur 12-06 05:04）', latest[:40].replace('\n', ' '))
        mo_owner = re.search(r'Harness 有沒有寫誰做[：:]\s*(\S+)', ask_text)
        if not mo_owner:
            add('CARD_ASK_OWNER', '要 Arthur 選或決定的卡，「最新」寫一行「Harness 有沒有寫誰做：有／沒有（檔與行號）」（TRPG-Heron 6b1b6aa45244）', latest[:40].replace('\n', ' '))
        elif mo_owner.group(1).startswith('有'):
            add('CARD_ASK_OWNER', 'Harness 已寫誰做，就不是 Arthur 的題：照條文做，事後讀回', mo_owner.group(0)[:40])
    # PO-Finch P&R-PO-Finch-5（Arthur 12-07 10:32「這是該問的嗎」、10:34「為什麼你會要我列」）：
    # 〈要你做什麼〉每一條自帶 gate（五類之一）與「已查原話：」；標「要他親手」再附「已試：」路徑與讀數
    for msec in re.finditer(r'^(?:\*\*要你做什麼\*\*[：:]?|#{2,4} 要你做什麼[：:]?)([^\n]*)\n(.*?)(?=^\*\*[^*\n]+\*\*[：:]|^#{1,4} |\Z)', body, flags=re.M | re.S):
        inline, rest = msec.group(1).strip(), msec.group(2)
        if re.match(r'^(無|沒有|不用)', inline):
            continue
        items = re.split(r'(?m)^(?=\d+\.\s)', rest)
        common = items[0]
        blocks = items[1:] if len(items) > 1 else ([inline + '\n' + rest] if inline or rest.strip() else [])
        for blk in blocks:
            head = (re.search(r'(?m)^\d+\.\s.*$', blk) or re.search(r'.+', blk)).group(0)[:40]
            gm = ARTHUR_GATE.search(blk)
            if not gm:
                add('CARD_ITEM_GATE', '〈要你做什麼〉每一條寫自己的「gate：」五類之一；五類都不是就自己做（GLOBAL L43/L88；P&R-PO-Finch-5）', head)
            if '已查原話' not in blk:
                add('CARD_ITEM_CANON', '〈要你做什麼〉每一條寫「已查原話：」bh.mem arthur-canon 查詢詞與結果；Arthur 已說過的就照做不問（P&R-PO-Finch-5）', head)
            else:
                _cl = next((l for l in blk.splitlines() if '已查原話' in l), '')
                if not re.search(r'bh\.mem\s*1\d{9}|Work@\w+:|Obsidian\.\w+:', _cl):
                    add('CARD_ITEM_CANON', '「已查原話：」那一行要帶出處座標（bh.mem 十位數 id，或 Work@<機器>:／Obsidian.<庫>: 座標）；查不到出處就不能寫成 Arthur 原話（PRR-PO-Finch-8）', head)
            if gm and gm.group(1) == '要他親手' and not re.search(r'已試[：:]', blk):
                add('CARD_ITEM_TRIED', '標「要他親手」要附「已試：」本席試過的路徑與讀數（P&R-PO-Finch-5）', head)
            _hist = re.search(r'(?m)^## (歷史|先前)', body)
            if gm and gm.group(1) == '要他親手' and '被擋 loom' not in blk and not (_hist and msec.start() > _hist.start()):
                add('CARD_GATE_HANDS', '「要他親手」只用在被擋 loom 也做不了的最終 fallback：要寫被擋 loom 為什麼也做不了；被平台擋下、可以打包的寫「被擋 loom」（GLOBAL R131L72；Arthur 12-07 r1225，bh.mem 1000008270）', head)
    # PO-Heron r1692（drift BP 12-07 14-31 P4）：最新段任何一行寫「gate：要他親手」卻沒提被擋 loom 為什麼不行，同樣擋
    for _ln in latest.splitlines():
        if re.search(r'gate[：:]\s*要他親手', _ln) and '被擋 loom' not in _ln and not re.search(r'「[^」]*gate[：:]\s*要他親手', _ln):
            add('CARD_GATE_HANDS', '「要他親手」只用在被擋 loom 也做不了的最終 fallback；可以打包的寫「被擋 loom」（GLOBAL R131L72；bh.mem 1000008270）', _ln.strip()[:40])
    # Machine evidence may appear between the answer and history outside code fences.
    h2 = re.findall(r'^## (.+?)[ 	]*$', outside, flags=re.M)
    names = [
        '最新' if h.startswith('最新') else
        '目前' if h.startswith('目前') else
        '回答' if h in ('回答', '狀態') else
        '歷史' if h.startswith(('歷史', '先前')) else
        'machine' if h.lower() == 'machine' else h
        for h in h2
    ]
    expected_order = ('最新', '目前', '回答', 'machine', '歷史')
    actual_order = list(dict.fromkeys(name for name in names if name in expected_order))
    if actual_order != [name for name in expected_order if name in actual_order]:
        add('CARD_ORDER', '最新 → 目前 → 回答 →（machine）→ 歷史（r1655 四段；machine 可選，Arthur 12-07 19:20）', ' → '.join(actual_order))
    # 看板卡（有 meta-bind 按鈕）H2 一律四段各一次；最新之前除卡名 H1 不得有 H2；最新裡不得有舊版段
    _board = 'meta-bind-button' in body or ('欄' in fm and any(x in p.as_posix() for x in ('/human/hot/', '/human/processing/')))
    if _board:
        if names.count('machine') > 1: add('CARD_LAYOUT_SECTIONS', '## machine 至多一次（回答下面、歷史上面）', 'machine 出現 ' + str(names.count('machine')) + ' 次')
        for k in ('最新', '目前', '回答', '歷史'):
            n = names.count(k)
            if n == 0: add('CARD_LAYOUT_SECTIONS', '四段都要有：## 最新／## 目前／## 回答／## 歷史（沒有要看的寫「沒有」）', '缺 ' + k)
            elif n > 1: add('CARD_LAYOUT_SECTIONS', '四段各一次', k + ' 出現 ' + str(n) + ' 次')
        if names and names[0] != '最新':
            add('CARD_LAYOUT_SECTIONS', '第一個 H2 是「## 最新」，之前不插段', '第一個 H2 是「' + h2[0][:20] + '」')
        approve = fm.get('kind') == 'approve' or p.name.startswith('認可卷')
        extra = [h for h, n in zip(h2, names) if n not in ('最新', '目前', '回答', 'machine', '歷史') and not (approve and re.match(r'E\d+｜', h))]
        if extra:
            add('CARD_LAYOUT_SECTIONS', 'H2 只有四段（加可選的 ## machine），其他內容降成 ### 放進四段裡', '多出：' + '、'.join(x[:16] for x in extra[:4]))
        ml = re.search(r'(?ms)^## 最新.*?(?=^## (?!#)|\Z)', body)
        if ml and re.search(r'(?m)^#{3,4} .*(早一版|舊版|先前版|上一版|\d{2}-\d{2} \d{2}[:：]\d{2}.{0,6}版)', ml.group(0)):
            add('CARD_LATEST_HAS_HISTORY', '最新只放新進來的；舊版段搬到「## 歷史」，還有更動要看的搬「## 目前」', re.search(r'(?m)^#{3,4} .*(早一版|舊版|先前版|上一版|\d{2}-\d{2} \d{2}[:：]\d{2}.{0,6}版).*$', ml.group(0)).group(0)[:40])
    # r1655：舊版面的「## 狀態」「## 目前（你的回答與狀態）」改成「## 回答」；H2 只留 最新／目前／回答／歷史（認可卷的實驗段除外）
    if re.search(r'^## 狀態[ \t]*$', outside, flags=re.M) or re.search(r'^## 目前（你的回答與狀態）', outside, flags=re.M):
        add('CARD_LAYOUT_V2', '四段版面：## 最新／## 目前（有更動要你看的）／## 回答（按鈕、選擇、其他、回答框）／## 歷史', '還用舊的「## 狀態」或「## 目前（你的回答與狀態）」')
    # PO-Heron r1596（Arthur 11-30 Speech B 討論卷 d9「drift: 沒有清掉輸入框  你可以呈現我已選了什麼  但是如果輸入框沒清空我就會以為你輪空了」；格式 Study-Heron 221b6ae28490）
    mh = re.search(r'^## (歷史|先前).*', body, flags=re.M | re.S)
    htxt = mh.group(0) if mh else ''
    if htxt:
        flat = re.sub(r'\s+', '', htxt); vals = []
        for k in ('討論', '認可'):
            v = fm.get(k) if isinstance(fm, dict) else None
            if isinstance(v, dict): vals += [(k + '.' + str(a), b) for a, b in v.items()]
        if isinstance(fm, dict) and fm.get('其他'): vals.append(('其他', fm.get('其他')))
        # r1661（PO-Goose 54ed92618238）：跟 CARD_ANSWER_UNPROCESSED 共用當前值身分——歷史要有「」“”"" 整句等於當前值的引文才算寫進歷史，
        # 不再比前 30 字子字串；同一值被判未處理時不要求清空（見 return 前）
        _qs = [re.sub(r'\s+', '', _x) for _t in ANSWER_QUOTE.findall(htxt) for _x in _t if _x]
        for key, v in vals:
            s = re.sub(r'\s+', '', str(v or ''))
            if s and s in _qs:
                add('CARD_INPUT_NOT_CLEARED', '回過的輸入框原文寫進歷史後清空', key)
        if 'INPUT[textArea' in htxt:
            add('CARD_HISTORY_INPUT', '歷史段裡沒有輸入框（舊段搬進歷史時拿掉 INPUT[...]）', '歷史段有 INPUT[textArea')
    # PO-Heron r1595（Portal-Heron e773d3dd61d0）：被擋卡最新段引用的包要是可執行 loom（有 LOOM.json 與 executor 節點）
    if p.name.startswith('被擋 loom｜') and 'human/hot' in str(p):
        import zipfile
        mz = re.search(r'^## 最新.*?(?=^## )', body, flags=re.M | re.S)
        for zn in sorted(set(re.findall(r'[\w.\-]+\.zip', mz.group(0) if mz else ''))):
            zp = [q for q in (WORK / '.bh/Loom&Weave/blocked-looms' / zn, WORK / '.bh/Loom&Weave/blocked-looms/superseded' / zn) if q.is_file()]
            if not zp: continue
            try:
                zf = zipfile.ZipFile(zp[0]); lm = json.loads(zf.read('LOOM.json'))
                okx = any((n.get('executor') or {}).get('argv') for n in lm.get('nodes', []))
            except Exception: okx = False
            if not okx: add('BLOCKED_CARD_LOOM', '被擋卡引用的包有 LOOM.json 與可執行節點（BLOCKED-LOOM v1.1）', zn)
    # PO-Heron r1594：Arthur 11-30 11:08（回報卡「其他」）「drift: 卷面結構錯誤 history應放最下面」：舊版降成 ### 放進 ## 歷史
    if re.search(r'^## 早一版', body, flags=re.M):
        add('CARD_HISTORY_BOTTOM', '舊版放在最下面的 ## 歷史 裡（### 早一版…）', '卡上還有 ## 早一版')
    # CARD_HOT_WRITER_GOOSE 已退場：Arthur 2026-12-03 卡上「之後G也還是要可以寫卡」、15:59「Gside回復工作能力」
    # （CLUSTER/Goose/GENERAL.md:24，PO-Heron r1666）；PO-Heron r1672 依 PO-Goose 4ad71b1eeeb6 回補移除。
    pm = re.search(r"^#{2,3}\s*(?:p&r|prr)\s*$(.*?)(?=^#{1,3}\s|\Z)", body, flags=re.M | re.S | re.I)
    if pm:
        # PO-Heron r1684；Arthur 2026-12-06 00:44「"四欄是「問題｜原因｜誰能解｜狀態」"這是錯的 "編號 PR-<席>-n" 用P&R 不然會跟github PR撞」、00:45「很多時候都是出現行爲認知雙偏差」、00:49「Loss是具體CL:錯誤.L1 觀測到是錯了什麼 然後要構建P&R 也就是Gradient(更新什麼)以及如何BP(怎麼更新)」。
        # P&R＝Loss 一行＋drift BP 層表；舊四欄只放過 12-06 01:00 前更新的卡（GLOBAL R131L111 (e)）。
        _sec = pm.group(1)
        rows_ = [l for l in _sec.splitlines() if l.strip().startswith('|')]
        hdr = [h.strip() for h in rows_[0].strip().strip('|').split('|')] if rows_ else []
        _hist = body.find('\n## 歷史')
        _historical = _hist != -1 and pm.start() > _hist
        _old_format = tuple(hdr) in PRR_PREVIOUS_HEADERS and (
            _historical or '2026-01-01' <= str(fm.get('更新', '')).replace('T', ' ', 1)[:16] < PRR_SIX_RECONCILED_AT
        )
        _none = not rows_ and re.search(r'^\s*(\*\*Loss\*\*[：:]\s*)?(無|沒有)', _sec, flags=re.M)
        if not _none:
            if hdr != PRR_HEADER and not _old_format:
                add('CARD_PNR_FORMAT', 'PRR＝Problem（舊稱 Loss）一行＋層表：' + '｜'.join(PRR_HEADER) + '（同 drift BP 卡）', '｜'.join(hdr)[:60] or '沒有表')
            _ls = [l for l in re.findall(r'^.*(?:Loss|Problem).*$', _sec, flags=re.M) if not l.lstrip().startswith('|')]
            if not _ls:
                add('CARD_PNR_FORMAT', 'PRR 先寫 Problem：具體錯誤（Arthur 原話或 block，加出錯的輸出）', '缺 Problem')
            if hdr in (PRR_HEADER, PRR_FIVE_HEADER) and not _historical:
                _lint_prr_rows(rows_[2:], add, fm.get('更新'), hdr)
            for _l in _ls:
                if not re.search(r'(?:P&R|PRR)-[\w-]+-\d+|帳\s*\d+', _l):
                    add('CARD_PNR_FORMAT', '每條 Problem 寫 PRR 帳號（PRR-<席>-n；舊號 P&R-<席>-n 照用）', _l.strip()[:40])
            # 每條 Loss 同輪寫進本席 PR.md（R131L125）；Gradient 欄的推測要寫怎麼證實（R131L111 (b)）
            _wr = str(fm.get('writer', '')).strip()
            _lp = WORK / 'Obsidian/BH/agent' / _wr / 'PR.md' if _wr else None
            _ledger = _lp.read_text(encoding='utf-8', errors='replace') if _lp is not None and _lp.exists() else None
            for _id in re.findall(r'(?:P&R|PRR)-[\w-]+-\d+', ' '.join(_ls)):
                if _ledger is not None and re.match(r'(?:P&R|PRR)-' + re.escape(_wr) + '-', _id) and ('| ' + _id + ' |') not in _ledger:
                    add('CARD_PNR_LEDGER', '每條 Loss 同輪寫進本席 PR.md（R131L125）', _id)
            for _r in rows_[2:]:
                _c = [x.strip() for x in _r.strip().strip('|').split('|')]
                if len(_c) > 1 and '推測' in _c[1] and not re.search(r'怎麼證|證法|要驗|驗證方式|讀回', _c[1]):
                    add('CARD_PNR_GUESS_HOW', 'Gradient 的推測要寫怎麼證實（R131L111 (b)）', _c[0][:30])
    if re.match(r"\d{2}-\d{2}｜今天", p.name):
        # Arthur 2026-11-30 17:3x WB「不要說什麼砍範圍 縮減什麼的」「把要補的一起放進residual」「別忘記每天一篇的論文」（R131L180；School-Heron 9cdaa7b364a8）
        for w_ in ('砍', '縮減', '減量', '有空再'):
            if w_ in body:
                add('CARD_SCHOOL_TODAY', '今日卡不寫砍範圍、縮減（讀書計畫是 deadline）', '有「' + w_ + '」')
        if 'residual' not in body.lower():
            add('CARD_SCHOOL_TODAY', '今日卡表裡有 residual 一列', '缺 residual')
        if '論文' not in body:
            add('CARD_SCHOOL_TODAY', '今日卡最後一項是每天一篇論文', '缺論文')
    for ph_ in re.findall(r"placeholder\((.*)\)\):", body):
        # Arthur 2026-11-30 17:17 截圖：提示文字含半形括號，Meta Bind 解析失敗、輸入框變 ERROR（School-Heron ad9a8be82672）
        if any(ch in ph_ for ch in "(),'"):
            add('CARD_MB_PLACEHOLDER', '輸入框提示文字不含半形 ( ) , \'（改全形）', ph_[:40])
    # R131L111（Arthur 2026-12-01 20:56 代謝卡其他「drift&&reject p&r table不符規範」；PO-Heron r1628）：
    # 回報卡的「## 最新」開頭先宣告這則 return 屬於哪一種：(1) 完全完成／(2) 部分完成＝有 block／(3) 承認智力有問題。
    # 只查 12-02 起更新的回報卡（drift BP 卡有自己的固定格式，不查），給各席一輪改版時間。
    if p.name.startswith('回報：') and not p.name.startswith('回報：drift BP') and str(fm.get('更新', '')) >= '2026-12-02':
        lat2_ = re.search(r'(?ms)^## 最新.*?(?=^## |\Z)', body)
        head2_ = lat2_.group(0)[:400] if lat2_ else ''
        if not re.search(r'[(（][123][)）]', head2_):
            add('CARD_RETURN_TYPE', '回報卡「## 最新」開頭先宣告 (1) 完全完成／(2) 部分完成／(3) 承認智力有問題（R131L111）', 'missing')
    # r1672（Arthur 12-03 21:30「以後的改動都要讓我可以看見影響」）：Domain BH 的回報卡，最新裡要有「### 影響」（12-04 起）
    if p.name.startswith('回報：') and not p.name.startswith('回報：drift BP') and str(fm.get('Domain', '')) == 'BH' and str(fm.get('更新', '')) >= '2026-12-04':
        lat3_ = re.search(r'(?ms)^## 最新.*?(?=^## (?!#)|\Z)', body)
        if not (lat3_ and re.search(r'(?m)^### 影響', lat3_.group(0))):
            add('CARD_IMPACT', 'Domain BH 回報卡的「## 最新」要有「### 影響」：改前／改後、誰感覺得到、每次多花多少、怎麼收回（GLOBAL 目標函數先行條）', 'missing')
    # PO-Heron r1685：舊四欄 p&r 的逐列檢查（CARD_PNR_REASON、CARD_PNR_SOLVABLE_NOW、CARD_PNR_MOVEUP、CARD_PNR_SELF_SOLVABLE）隨舊表代謝；帳號與推測檢查併進上面的 P&R 段。
    # Arthur 11-30 drift BP 卡 reject「root問題衍生出子問題後  llm會回答完子問題就return 以為任務完成」：
    # 卡上提到根問題（ROOT-<席>-n）就要寫一行根問題現況；還差東西時不能宣告 (1) 完全完成（PO-Heron r1611）
    if re.search(r'ROOT-[A-Za-z]+(?:-[A-Za-z]+)?-\d+', body):
        lat_ = re.search(r'(?ms)^## 最新.*?(?=^## (?:回答|狀態|歷史)|\Z)', body)  # r1656c：四段後，最新＋目前都是卡的現況（目前＝之前寫過、還要看的）
        lat_ = lat_.group(0) if lat_ else ''
        rl_ = re.search(r'\*\*根問題\*\*：[^\n]*還差：([^\n]*)', lat_)
        if not rl_:
            add('CARD_ROOT', '最新要有一行「**根問題**：ROOT-…「原話」｜驗收 x/y 過｜還差：…」', 'missing')
        elif re.search(r'[(（]1[)）]', lat_[:400]) and rl_.group(1).strip().rstrip('。') not in ('無', ''):
            add('CARD_ROOT', '根問題還差東西時不能宣告 (1) 完全完成；子問題做完只是根驗收其中一條', rl_.group(1)[:40])
    if re.search(r"\[\[Main/", body):
        # Arthur 2026-11-30 15:17 WB「打不開?」：庫根就是 Main，連結寫 [[Main/…]] 點不開；卡會搬家，寫卡名就好
        add('CARD_WIKILINK_VAULT_ROOT', '連結只寫卡名或從庫根（Main 之下）寫起', '有 [[Main/…')
    if p.name.startswith("回報：drift BP"):
        # Arthur（drift BP 12-07 14-31 其他欄，12-08 01:25 前）「以後所有Drift卡都要雙方POreview過」：進 hot Ready 前兩位 PO 都要在「已審核」留章（GLOBAL R131L152 下一條；PO-Heron 12-10）
        if '/human/hot/' in str(p.resolve()) and str(fm.get('欄', '')).strip() == 'Ready' and str(fm.get('更新', '')) >= '2026-12-10':
            _rv = ' '.join(str(x) for x in (fm.get('已審核') or []))
            _miss = [po for po, al in (('PO-Heron', ('PO-Heron', 'PO-Finch')), ('PO-Goose', ('PO-Goose',))) if not any(x in _rv for x in al)]
            if _miss:
                add('CARD_DRIFT_TWO_PO', 'drift BP 卡進 hot Ready 前，PO-Heron 與 PO-Goose 都要在「已審核」留「<PO> MM-DD HH:MM」（Arthur「以後所有Drift卡都要雙方POreview過」）', '缺 ' + '、'.join(_miss))
        # Arthur 2026-11-25 01:23「你drift report 卡的格式固定好 我說要加的要加」：照 模板/drift BP 回報卡.md（R131L152）
        m = re.search(r"^## 最新.*?(?=^## (?:回答|狀態|歷史))", body, flags=re.M | re.S)  # r1656c：BP 本體在最新或目前都算（新回覆進來後 BP 本體會降到目前）
        latest = m.group(0) if m else ""
        for label in ("**Loss（Arthur 原話）**", "**出錯的輸出**", "**BP 範圍與每一層的更新**", "**還沒更新的**"):
            if label not in latest:
                add("CARD_BP_FORMAT", "「## 最新」或「## 目前」裡有 " + label + "（模板/drift BP 回報卡.md）", "缺")
        rows = re.findall(r'^\|.*\|[ \t]*$', latest, flags=re.M)
        header = _prr_cells(rows[0]) if rows else []
        historical_header = (
            tuple(header) in PRR_PREVIOUS_HEADERS
            and '2026-01-01' <= str(fm.get('更新', '')).replace('T', ' ', 1)[:16] < PRR_SIX_RECONCILED_AT
        )
        if header == PRR_HEADER or (header == PRR_FIVE_HEADER and historical_header):
            _lint_prr_rows(rows[2:], add, fm.get('更新'), header)
        elif not historical_header:
            add('CARD_BP_FORMAT', 'PRR 表欄位＝' + '｜'.join(PRR_HEADER), '｜'.join(header) if header else '沒有 PRR 表')
        for row in rows[2:]:
            cells = _prr_cells(row)
            if historical_header and '狀態／讀回' in header and len(cells) >= 5 and not re.search(r'Work@[\w.-]+:|Obsidian\.\w+:|OB:|體外：', cells[4]):
                add('CARD_BP_COORD', '「狀態／讀回」附改動座標', cells[0][:30])
            solution = re.match(r'^P[1-9]\d*\s+Solution\b', cells[0]) if cells else False
            if len(cells) >= 3 and (historical_header or solution) and not (re.search(r'Work@[\w.-]+:|Obsidian\.\w+:|OB:|Harness:|體外：', cells[2]) and re.search(r':\d+|L\d+|第\s*\d+\s*行', cells[2])):
                add('CARD_BP_METHOD_COORD', '「更新方法」給 BH 座標與行號（R131L152）', cells[0][:30])
    # PO-Heron r1692；Arthur 2026-12-07 10:46 report卷｜BH 回答框「drift:"還差" 能作卻沒作」（GLOBAL R131L113 問題現場解決）：
    # 「最新」裡的「還差／還沒做」每一項都要寫卡在哪個外部條件（等誰、gate、擋下原文），只寫截止＝能做卻沒做。
    _lm = re.search(r"^## 最新.*?(?=^## )", body, flags=re.M | re.S)
    if _lm:
        _blk = None
        for _ln in _lm.group(0).splitlines():
            if re.match(r"^(\*\*)?(還差|還沒做)", _ln.strip()) or re.match(r"^- 還差", _ln.strip()):
                _inline = _ln.split("：", 1)[1].strip() if "：" in _ln else ""
                _blk = not _inline  # 「還差：」後面沒字才往下收子項；行內已寫就只看這一行
                _items = [_inline] if _inline else []
            elif _blk and _ln.strip().startswith("- "):
                _items = [_ln.strip()[2:]]
            elif _blk and _ln.strip() and not _ln.strip().startswith("- "):
                _blk = None; _items = []
            else:
                _items = []
            for _it in _items:
                if not re.search(r"等|卡在|gate|擋|需要 Arthur|要你|無$|沒有$", _it):
                    add("CARD_PENDING_NO_BLOCKER", "「還差／還沒做」每項寫卡在哪個外部條件；本席能做的當輪做完（R131L113；Arthur 12-07 10:46）", _it.strip()[:50])
    # PO-Heron r1692（Portal-Heron 377a00b78b7f 提案；Arthur 2026-12-07 11:52 Tailnet 卡其他「drift:訊息缺失:所以我要打什麼指令?」）：
    # 「最新」裡「要你做」那一段（到下一個粗體標籤或 H2）要有 ```區塊、`指令`、http 網址、BH 座標，或明寫「這步沒有指令」。
    if _lm:
        _ask = re.search(r"^\s*[-*]?\s*(\*\*)?要你做.*?(?=^\s*[-*]?\s*\*\*[^*\n]+\*\*|\Z)", _lm.group(0), flags=re.M | re.S)
        if _ask and re.match(r"^\s*[-*]?\s*(\*\*)?要你做[^：:\n]*[：:]\s*(\*\*)?\s*(無|沒有)\s*$", _ask.group(0).strip().split("\n")[0]):
            _ask = None  # 「要你做什麼：無」不是交辦
        if _ask and not re.search(r"```|`[^`\n]+`|https?://|Obsidian\.\w+:|Work@[\w.-]+:|BH:\w|沒有指令|不用打指令", _ask.group(0)):
            add("CARD_HANDOFF_NO_ACTION", "「要你做」寫出要打的指令（```shell）、網址或 BH 座標，沒有指令就明寫「這步沒有指令」", _ask.group(0).strip()[:50])
    # PO-Heron r1535（Study-Heron 11-25 01:41）：panel head 把卡上的 %% 都當 Arthur 的文字標註（R131L154）。
    # 席位寫卡不得有裸的 %%；要提到就放進 `行內程式碼`。卡上已有 Arthur 的標註時，處理完（寫進歷史）才放行。
    for ln in _strip_fences(body).splitlines():
        if '%%' in re.sub(r'`[^`\n]*`', '', ln):
            add('CARD_RAW_ANNOT', '卡上沒有未處理的 %% 標註；席位要提到 %% 請用行內程式碼', ln.strip()[:60])
            break
    # PO-Heron r1554：清空的「其他」後面不能還掛著縮排行（YAML 會把殘字併進值，Arthur 11-25 指出教學卷殘字）
    m = re.search(r'^其他: ""\n((?:[ \t]+\S.*\n)+)', text, flags=re.M)
    if m:
        add('CARD_OTHER_RESIDUE', '清空的「其他」後面沒有縮排殘行（先把內容寫進歷史再清）', m.group(1).strip()[:40])
    # PO-Heron r1554：認可卷（Arthur 11-26 00:5x「對每個實驗你要畫出L2架構圖 說明L2想法與目標  L1說明作法…如果是變種 那麼只要標出不同之處即可」）
    if fm.get('kind') == 'approve' or p.name.startswith('認可卷'):
        # PO-Heron r1680（Study-Heron drift BP 12-05 提案三；Arthur 12-05「認可卷一個 roadmap 一張、認可後當輪收」）
        _rm = str(fm.get('roadmap') or '').strip()
        if _rm and '/human/hot/' in str(p.resolve()):
            for _o in sorted(p.parent.glob('認可卷*.md')):
                if _o.resolve() == p.resolve():
                    continue
                _om = re.search(r'^roadmap:\s*(.+)$', _o.read_text(encoding='utf-8'), flags=re.M)
                if _om and _om.group(1).strip().strip('"') == _rm.strip('"'):
                    add('CARD_APPROVE_DUP', '同一個 roadmap 在 hot 只留一張認可卷（新實驗併進那張）', _o.name[:60])
                    break
        _ok = fm.get('認可') if isinstance(fm.get('認可'), dict) else {}
        if any(str(v or '').strip() for v in _ok.values()) and str(fm.get('欄', '')).strip() == 'Ready':
            add('CARD_APPROVE_UNCOLLECTED', '認可欄已有字就當輪收卡（欄移出 Ready、寫進歷史）', '欄=Ready')
        secs = re.split(r'^#{2,3} (E\d+)｜', body, flags=re.M)
        if len(secs) < 3 and '目前沒有待認可的實驗' not in text:
            add('CARD_APPROVE_FORMAT', '每個實驗一段「## E<n>｜…」或回答段裡的「### E<n>｜…」；沒有待認可項時寫「目前沒有待認可的實驗」（r1562、r1655）', '沒有實驗段')
        for eid, sec in zip(secs[1::2], secs[2::2]):
            sec = re.split(r'^#{2,3} (?!#)', sec, flags=re.M)[0]
            miss = []
            # r1562：圖可用 Figma 匯出（png／svg）或 Excalidraw（Arthur 11-26 11:2x「圖表要用專業圖標 我們design.academic有規定過了」）
            n_fig = len(re.findall(r'!\[\[[^\]]+\.(?:excalidraw|png|svg)(?:\|[^\]]*)?\]\]', sec))
            if n_fig < 2: miss.append('L2 與 L1 兩張架構圖（Figma 匯出 png／svg 或 Excalidraw；Arthur 11-26 09:5x「以後一律都要畫L2&&L1架構圖」）')
            if ('L1 作法' not in sec or 'L2 想法' not in sec) and '不同處' not in sec: miss.append('L2 想法與目標＋L1 作法（變種寫「不同處」）')
            if ('認可.' + eid.lower()) not in sec: miss.append('認可.' + eid.lower() + ' 輸入框')
            if miss:
                add('CARD_APPROVE_FORMAT', eid + ' 段要有 ' + '、'.join(miss), '缺')
    # PO-Finch 12-07（Arthur 2026-12-07 16:07「你應該還記得handoff有哪些種類吧?  那就是卡的種類   卡跟卷都可以進hot  都有各自的種類」，bh.mem 1000008287）：
    # 卡的「分類」＝GLOSSARY handoff.<category> 六類；卷（檔名「…卷｜」）的 kind＝卷種
    _HANDOFF = ('notice', 'request', 'action', 'decision', 'result', 'incident')
    _VOL_KINDS = ('plan', 'discuss', 'report', 'approve', 'teach', 'residual', 'action')  # action：Arthur 12-09 20:05
    if re.match(r'^[^｜/]*卷｜', p.name) or str(fm.get('role', '')).strip() == 'volume':  # role: volume＝卷（PO-Heron 12-10，hot_place 同步）
        if str(fm.get('kind', '')).strip() not in _VOL_KINDS:
            add('CARD_KIND', '卷的 frontmatter「kind」寫卷種：' + '／'.join(_VOL_KINDS) + '（Arthur 12-07 16:07，bh.mem 1000008287）', str(fm.get('kind', '沒有這欄'))[:20])
    # 只管看板卡（human／scrumban 底下）；知識頁、實驗說明頁不是卡（Study-Heron 1084cdcf978f，PO-Heron r1645）
    elif any(_pt in ('human', 'scrumban') for _pt in p.parts) and str(fm.get('分類', '')).strip() not in _HANDOFF:
        add('CARD_KIND', '卡的「分類」寫 handoff 六類之一：' + '／'.join(_HANDOFF) + '；回報與 drift BP 卡寫 result（Arthur 12-07 16:07，bh.mem 1000008287）', str(fm.get('分類', '沒有這欄'))[:20])
    # PO-Heron r1682（Arthur 2026-12-06 00:42「你在所有卷的基礎metadata加一個常駐的開關」「若我還沒閱讀 下一則出現了 就append進去」；00:43「只要還在ready代表我還沒讀」）
    _VOL = ('plan卷', '討論卷', 'report卷', '認可卷', '精讀卷', '教學卷')
    if p.name.startswith(_VOL) and str(fm.get('常駐', '')).strip().lower() not in ('true', 'false'):
        add('CARD_RESIDENT_FIELD', '卷的 metadata 要有「常駐: true／false」；除非 Arthur 標明，預設 false（跑完就代謝）', str(fm.get('常駐', '沒有這欄'))[:20])
    def _rkey(name):
        m = re.match(r'^(?:report卷｜|回報：)([^｜（(]+)', name)
        return m.group(1).strip() if m else ''
    _rk = _rkey(p.name)
    if _rk and not p.name.startswith('回報：drift BP') and '/human/hot/' in str(p.resolve()):
        for _o in sorted(p.parent.glob('report卷｜*.md')):
            if _o.resolve() == p.resolve() or _rkey(_o.name) != _rk:
                continue
            _ot = _o.read_text(encoding='utf-8')
            if re.search(r'^常駐:\s*true', _ot, flags=re.M):
                add('CARD_REPORT_APPEND', '同一 domain 已有常駐 report卷：還在 Ready（Arthur 還沒讀）就 append 進它的「最新」；已移進 Active 之後，舊「最新」移進歷史再寫新的，不另開卡', _o.name[:60])
                break
    # PO-Heron r1560：討論卷的回覆直接 merge 進源題目（Arthur 11-26 09:5x「討論卷的更新要直接merge 這點是特殊的」）
    # r1656e（P&R-PO-Heron-405；Study-Goose 2fde6052222d、PO-Goose 1ff0a527bfda）：plan卷／討論卷出題與讀卷的共用檢查
    if p.name.startswith(('討論卷', 'plan卷')):
        _live = re.search(r'(?ms)^## 最新.*?(?=^## (?:回答|狀態|歷史)|\Z)', body)
        _live = _live.group(0) if _live else ''
        _ASK = r'要討論的|要你決定|請你決定|你覺得|你決定|要不要|可不可以|批准|認可嗎|跑不跑|[？?]\s*$'
        for _para in re.split(r'\n\s*\n', _live):
            _q = _para.strip()
            if not _q or _q.startswith(('```', '|', 'INPUT[')) or not re.search(_ASK, _q, flags=re.M):
                continue
            if re.search(r'不再問|不用你|不必你|沒有要你', _q):
                continue
            _s = _q[:60].replace('\n', ' ')
            if re.search(r'RQ\s*\d|三個 ?RQ|三條線索|線索', _q) and re.search(r'哪一條|哪一個|哪一題|選一|三選一|二選一|挑一|最值得|先做哪|只做一|只選一', _q):
                add('CARD_PLAN_MANDATORY_CHOICE', '必做的 RQ／線索不能問成取捨；問「要補什麼設計」', _s)
            if re.search(r'#\d{3}', _q) and re.search(r'已排隊|已排進|排隊中|已認可|已核准|已批准|queue', _q) and re.search(r'要不要|可不可以|批准|認可嗎|你決定|跑不跑', _q):
                add('CARD_PLAN_REASK_QUEUED', '已排隊或已認可的實驗不再問；照排程跑、結果出來再報', _s)
            if re.search(r'基本比較|基本配對|基線比較|baseline', _q, flags=re.I) and re.search(r'要不要|可不可以|批准|你決定|跑不跑', _q):
                add('CARD_PLAN_REASK_ROUTINE', '基本比較是例行分析，直接做、報結果，不拿來問', _s)
            if re.search(r'#\d{3}', _q) and re.search(r'已跑完|跑完了|已完成|完成了', _q) and re.search(r'新設計|要不要做|要不要跑', _q):
                add('CARD_PLAN_DONE_AS_NEW', '跑完的結果是證據，不是要你批准的新設計', _s)
    # 讀卷：Arthur 寫了字的欄位（其他、輸入框綁定的欄位）卡上要有處理紀錄（欄位名或字的前 10 字出現在別處）
    if 'INPUT[' in body or re.search(r'(?m)^其他:\s*\S', text):
        try:
            import yaml as _y
            _fm = _y.safe_load(text[4:text.find('\n---', 4)]) if text.startswith('---\n') else {}
            _fm = _fm if isinstance(_fm, dict) else {}
        except Exception:
            _fm = {}
        _keys = {'其他'} | {k for k in re.findall(r'INPUT\[[^\]\n]*?:([^\]\s:]+)\]', body)}
        for _k in sorted(_keys):
            _v = _fm
            for _part in _k.split('.'):
                _v = _v.get(_part) if isinstance(_v, dict) else None
            if not isinstance(_v, str) or not _v.strip():
                continue
            _head = re.sub(r'\s+', '', _v)[:10]
            _body_wo = re.sub(r'INPUT\[[^\]\n]*\]', '', body)
            # r1657（PO-Goose 4de2038f9c5b）：只提欄名或抄原文不算處理；同一段要有處置字，且不能寫未處理／待處理
            _leaf = _k.split('.')[-1]
            _DONE = r'處置：|處理：|處理結果|照做|已做|已改|已回|已排|已寫進|已補|已畫|已採用|採用|不做|不採|改成|已處理|已收進|已批|一起批|已嵌'
            _NOT = r'未處理|尚未處理|待處理|等待處理|還沒處理|未完成|還沒做|待補|還沒補|待辦'
            # r1658（PO-Goose e5b11e9e95ae）：處置要綁當前值，舊值的回條不能抵銷新值
            import hashlib as _hl
            _sig = _hl.sha256(_v.strip().encode('utf-8')).hexdigest()[:8]
            # r1659（PO-Goose 54613bb1a291）：標記那行寫待處理＝仍是待辦；引用要比當前整值，不比前綴
            # r1660（PO-Goose c91d2fa58367）：處置看整個區塊（標記行到下一個空行），要有完成字、不能有待辦字；「已讀」只是收件
            _ok = any(re.search(_DONE, _m.group(1)) and not re.search(_NOT, _m.group(1))
                      for _m in re.finditer(r'處置\[' + re.escape(_k) + r'@' + _sig + r'\][:：]((?:[^\n]|\n(?!\s*\n))*)', _body_wo))
            _full = re.sub(r'\s+', '', _v)
            # 引用要是完整引文：引號內去空白後整句等於當前值，不是較長舊句的子字串
            _quoted = lambda _pp: any(re.sub(r'\s+', '', _x) == _full for _t in ANSWER_QUOTE.findall(_pp) for _x in _t if _x)
            if not _ok:
                for _pp in re.split(r'\n\s*\n', _body_wo):
                    _pp_nq = ANSWER_QUOTE.sub(' ', _pp)  # r1692：引文裡的「未完成」是 Arthur 的話，不算待辦
                    if _full and _quoted(_pp) and re.search(_DONE, _pp_nq) and not re.search(_NOT, _pp_nq):
                        _ok = True; break
            if _head and not _ok:
                add('CARD_ANSWER_UNPROCESSED', 'Arthur 在框裡寫的字要有處置：同一段用「」整句引用他寫的原話，接著寫「處置：…」（「已讀」不算；不要在卡上寫「處置[框@雜湊]」這種機器標記，r1676，Arthur 12-04 00:20「格式有誤"[re2@d5d8ced1]"」）', _k + '@' + _sig + '：' + _v.strip()[:30])
    # PO-Heron r1633：R131L185 plan卷＝綁定一個 roadmap 的常駐討論卷，討論卷的規則一併適用，卷首（前 800 字）要寫明綁哪個 roadmap
    if p.name.startswith('plan卷') and not re.search(r'roadmap|Roadmap|ROADMAP', body[:800]):
        add('CARD_PLAN_ROADMAP', 'plan卷卷首寫明綁定哪個 roadmap（R131L185）', '卷首沒有 roadmap')
    if p.name.startswith(('討論卷', 'plan卷')):
        for m in re.finditer(r'^#{2,4} [^\n]*(本輪|你問的)[^\n]*$', body, flags=re.M):
            add('CARD_DISCUSS_MERGE', '討論卷的回覆 merge 進源題目段落，不另開「本輪」「你問的」小段', m.group(0)[:40])
    # PO-Heron r1566：訓練過程段格式（Arthur 11-26 16:10 WB「drift:對於這種訓練問題寫一份report」；格式由 Study-Heron r1023 abaa00871c5e 定）
    mt = re.search(r"^### 訓練過程[^\n]*\n(.*?)(?=^## |\Z)", body, flags=re.M | re.S)
    if mt:
        sec = mt.group(1); miss = []
        if not re.search(r"^\|\s*項目\s*\|.*\|\s*怎麼讀\s*\|\s*$", sec, flags=re.M): miss.append("表頭「項目｜本組｜對照組｜怎麼讀」")
        for lab in ("設定", "原始 loss", "震盪", "驗證", "梯度範數"):
            if not re.search(r"^\|\s*" + re.escape(lab), sec, flags=re.M): miss.append("「" + lab + "」列")
        if not re.search(r"!\[\[[^\]]+\.(?:png|svg)", body): miss.append("疊圖（原始＋平滑、epoch 邊界、驗證點、對照組）")
        if not re.search(r"^### 判讀", sec, flags=re.M): miss.append("### 判讀")
        if not re.search(r"^### 下一步", sec, flags=re.M): miss.append("### 下一步")
        if miss: add("CARD_TRAIN_REPORT", "訓練過程段要有 " + "、".join(miss) + "（GLOBAL〈八〉）", "缺")
    # r1662（Arthur 12-03 10:40、11:22）：卡上提到 EP 實驗要連到實驗說明頁，編號寫完整
    _exp_dir = Path(os.environ.get('BH_EXPERIMENT_PAGES') or next((q for q in (Path('/mnt/d/Work/Obsidian/Main/知識/實驗'), Path(os.environ.get('WORK_ROOT') or Path.home() / 'Work') / 'Obsidian/Main/知識/實驗') if q.is_dir()), Path('/nonexistent')))
    for _sec in re.finditer(r'(?ms)^## (最新|目前).*?(?=^## (?!#)|\Z)', body):
        for _ln in _strip_fences(_sec.group(0)).splitlines():
            _ids = re.findall(r'EP\s*#?\s*(\d{3,})', _ln)
            if not _ids:
                continue
            for _i in _ids:
                if len(_i) != 10:
                    add('CARD_EP_ID_SHORT', 'EP 編號寫完整 10 碼（例如 1200000443），不寫 #443', _ln.strip()[:60])
            # r1667（Study-Heron 68b10b80f414）：表格列裡別名要寫 [[頁\|別名]]，取連結目標時去掉尾端反斜線
            _links = [l.rstrip('\\').strip() for l in re.findall(r'\[\[([^\]|#]+)', _ln)]
            _ok = [l for l in _links if (not _exp_dir.is_dir()) or (_exp_dir / (l.split('/')[-1] + '.md')).exists()]
            # r1671（PO-Goose 43ab23d94526 第 2 點）：連到的頁要真的寫著這一行的 EP 完整 ID，連錯頁也要抓
            _full = [i for i in _ids if len(i) == 10]
            if _ok and _full and _exp_dir.is_dir():
                # r1672（PO-Goose 12-03 21:41 反審）：頁內比較段提到別組編號不算；有「## EP 紀錄」就只認那一段登記的實驗與跑次
                def _reg(_t):
                    _m = re.search(r'(?ms)^## EP 紀錄[^\n]*\n(.*?)(?=^## (?!#)|\Z)', _t)
                    return _m.group(1) if _m else _t
                _txt = ''.join(_reg((_exp_dir / (l.split('/')[-1] + '.md')).read_text(encoding='utf-8', errors='replace')) for l in _ok)
                _miss = [i for i in _full if i not in _txt]
                if _miss:
                    add('CARD_EP_REF_WRONG_PAGE', '連到的實驗說明頁要寫著這一行的 EP 編號（' + '、'.join(_miss) + '）', _ln.strip()[:60])
            if not _ok:
                add('CARD_EP_REF_NO_LINK', '提到 EP 實驗的那一行要連到實驗說明頁 [[<研究線>-<組>]]（Obsidian.Main:知識/實驗/，照模板〈實驗說明頁〉）', _ln.strip()[:60])
    # PO-Heron r1674（Study-Heron 12-03 22:55 drift BP 兩條 lint 提案，經協調者轉；Arthur 22:19「在有已知可推進時return」）
    def _sec(h):
        m_ = re.search(r'^## ' + h + r'[^\n]*\n.*?(?=^## (?!#)|\Z)', body, flags=re.M | re.S)
        return m_.group(0) if m_ else ''
    _live = re.sub(r'「[^」]*」', '', _sec('最新') + '\n' + _sec('目前'))
    _live = re.sub(r'`[^`\n]*`', '', _live)
    # (a) Arthur 答過的題還掛在最新／目前：答案在卡上（選擇有值或欄已進 Arthur 回過的欄）而問句還在；真有新題，題前寫「新題：」
    _fmd = fm if isinstance(fm, dict) else {}
    _choice = _fmd.get('選擇')
    _has_choice = bool(_choice) if isinstance(_choice, (list, dict)) else str(_choice or '').strip() not in ('', '[]', '""', "''")
    _answered = _has_choice or str(_fmd.get('欄', '')).strip() in ('Processed', 'Arthur 已回', 'Accepted')
    _asks_live = (re.search(r'(^|[\s（(、])A\s*[＝=：:]', _live) and re.search(r'(^|[\s（(、])B\s*[＝=：:]', _live)) or re.search(r'請你?(選|決定|裁示|拍板)|要你(選|決定)', _live)
    if _answered and _asks_live and '新題：' not in _live:
        add('CARD_ANSWERED_STILL_OPEN', 'Arthur 答過的題連同 A／B 選項移進「## 歷史」，最新只寫處置；真有新題，題前寫「新題：」', (_asks_live.group(0) if hasattr(_asks_live, 'group') else '')[:20])
    # (b) 寫「下一輪做」卻沒有外部條件：本席自己能做的當輪做；真要延後，同一行寫等誰、等什麼
    _DEFER = r'下一?輪(再|才|補|做|改|處理|跑|看|寄|修|開)|下一版(再|才|補|做|改|處理|修)|下次再|之後再|晚點(再|做|補)|稍後(再|做|補)|改天|回頭再|明天再|往後放'
    _EXT = r'等[^等]|依賴|卡在|外部|Arthur|gate|同步|被擋|擋下|排程|自醒|deadline|時間到|交給|交 |回件|回信|一輪最多一版|跑完|訓練中'
    for _ln in _live.splitlines():
        if not _ln.lstrip().startswith('#') and re.search(_DEFER, _ln) and not re.search(_EXT, _ln):
            add('CARD_DEFER_SELF', '本席自己現在能做的當輪做完再寫；真要延後，同一行寫卡在哪個外部條件（等誰、等什麼）', _ln.strip()[:50])
    # CARD_NOISE（Arthur 2026-12-06 12:15「我去看卡時不要讓我看到 "這件事已經好了"」「我以後不要再卡上讓我看到廢話」）：最新／目前只放他還要讀或處理的
    _NOISE = r'已經?好了|已完成|已解決|已處理完|已修好|不用回|沒有要你回|無須回覆|沒有新的|以下為先前紀錄|先前紀錄|上一版最新|早一版|僅供參考|供參考|已移到歷史|搬到歷史|過程如下'  # Study-Heron 12-07 03:06：拿掉「怎麼走到這裡」，它是 CARD_TOPIC_NO_PREAMBLE 要求的題首句（Arthur 12-07 03:01 BP 卡「打架就是代謝沒做完啊 都拖多久了」）
    for _ln in _live.splitlines():
        _mn = re.search(_NOISE, _ln)
        if _mn and '新題：' not in _ln:
            add('CARD_NOISE', '卡上只留 Arthur 還要讀或處理的；已完成、不用回、舊版、過程說明移進「## 歷史」或刪掉，沒剩要他做的就移出 hot', _mn.group(0) + '：' + _ln.strip()[:40])
    if p.name.startswith('被擋 loom'):
        _bl = [_r / 'Loom&Weave' / 'blocked-looms' for _r in Path(__file__).resolve().parents[1:4]]
        for _z in re.findall(r'blocked-looms/([^`\s]+?\.zip)', _sec('最新') + _sec('目前')):
            if not any((_d / _z).exists() for _d in _bl):
                add('CARD_NOISE', '被擋 loom 卡只列還在 blocked-looms/ 等放行的包；放行或撤掉的當輪從卡上拿掉', _z[:50])
    # PO-Heron r1675（Arthur 2026-12-04 00:18 Study-Heron「adjust&&reverse:書寫沒有依照閱讀方便性進行格式化  如換行」）：一段一件事，長段拆開
    _txt = re.sub(r'(?ms)^```.*?^```[^\n]*$', '', _sec('最新') + '\n\n' + _sec('目前'))
    for _para in re.split(r'\n\s*\n', _txt):
        _ls = [x for x in _para.strip().splitlines() if x.strip()]
        if not _ls or re.match(r'\s*(#|\||>|[-*+] |\d+[.)、] |`?INPUT\[|<)', _ls[0]):
            continue
        _flat = re.sub(r'\s+', '', ''.join(_ls))
        _flat = re.sub(r'\[\[[^\]|]*\|([^\]]*)\]\]', r'\1', _flat)
        if len(_flat) > 160:
            add('CARD_WALL_OF_TEXT', '一段只講一件事、不超過 160 字；並列的改條列，先後的改編號（GLOBAL 照閱讀方便排版）', str(len(_flat)) + ' 字：' + _flat[:24])
    # PO-Heron r1675（Arthur 2026-12-04 00:32 Study-Heron「drift:每個topic結尾都是一個回答區  你plan卷沒有」「adjust:每個topic開頭要簡要說明本topic的議程與故事(前因後果)」）
    if re.match(r'(討論卷|plan卷)', p.name):
        for _sname in ('最新', '目前'):
            for _blk in re.split(r'(?m)^(?=### )', _sec(_sname))[1:]:
                _head = _blk.splitlines()[0][4:].strip()
                _istopic = bool(re.search(r'^(題\s*\d|[dD]\d+｜|\d+[.、]\s)|[？?]\s*$', _head)) or bool(re.search(r'INPUT\[[^\]]*:討論\.', _blk))
                if not _istopic or re.search(r'處置|代號|用語', _head):
                    continue
                _bt = re.sub(r'(?ms)^```.*?^```[^\n]*$', lambda m_: m_.group(0) if 'INPUT[' in m_.group(0) else '', _blk)
                if 'INPUT[' not in _bt:
                    add('CARD_TOPIC_NO_ANSWER_ZONE', '每個題結尾放回答框（INPUT[textArea…:討論.<id>]）', _head[:30])
                _top = _blk[:600]
                if not (re.search(r'這題要決定|議程', _top) and re.search(r'怎麼走到這裡|前因|來由', _top)):
                    add('CARD_TOPIC_NO_PREAMBLE', '每個題開頭先寫「**這題要決定**：…」與「**怎麼走到這裡**：…」', _head[:30])
    # Portal-Heron 12-06 23:5x drift BP（Arthur 12-06 在〈report卷｜Socratic（常駐）〉其他欄「drift:沒有每topic下面放輸入框 我必須到這裡才能文字回應」）：
    # 常駐 report卷「最新」裡每個 ### 件也要有自己的回應框；上面那段只管討論卷／plan卷，report卷漏掉。
    if p.name.startswith('report卷'):
        for _blk in re.split(r'(?m)^(?=### )', _sec('最新'))[1:]:
            _head = _blk.splitlines()[0][4:].strip()
            _bt = re.sub(r'(?ms)^```.*?^```[^\n]*$', lambda m_: m_.group(0) if 'INPUT[' in m_.group(0) else '', _blk)
            if 'INPUT[' not in _bt:
                add('CARD_TOPIC_NO_ANSWER_ZONE', 'report卷「最新」每一件結尾放自己的回應框（INPUT[textArea…:回報.<id>]）', _head[:30])
    # Portal-Heron 12-07 01:1x drift BP（Arthur 12-07 00:42 在〈report卷｜Socratic（常駐）〉其他欄「你是不會換行?」；
    # 同類第二次：12-04 00:18「書寫沒有依照閱讀方便性進行格式化 如換行」）。CARD_WALL_OF_TEXT 只量段落，條列一行塞好幾句抓不到。
    # 「最新」「目前」裡每一行（含條列項）只放一句：兩個以上句號，或去掉座標與行內碼後超過 120 字，就報 CARD_LINE_MULTI。
    # 只管 report卷與回報卡（教學卷、精讀卷的講解本來就是段落，先不擋；要擴大由 PO-Heron 定）
    _txt2 = re.sub(r'(?ms)^```.*?^```[^\n]*$', '', _sec('最新') + '\n' + _sec('目前')) if p.name.startswith(('report卷', '回報')) else ''
    for _ln in _txt2.splitlines():
        _t = _ln.strip()
        if not _t or _t.startswith(('#', '|', '>', '<', '**根問題**')):
            continue
        _c = re.sub(r'`[^`]*`|(Work@|Obsidian\.|OB:)\S+|https?://\S+|\[\[[^\]]*\]\]', '', _t)
        if len(re.findall(r'[。！？]', _c)) >= 2 or len(_c) > 120:
            add('CARD_LINE_MULTI', '一行只放一句；長的拆成條列或子項（Arthur 12-07 00:42「你是不會換行?」）', _t[:30])
    # ── School-Heron 12-07 07:2x 補丁（PO-Heron r1686 請寫、審後併入）：三條 ──
    import datetime as _dt
    # (1) CARD_TIME_FUTURE（P&R-School-Heron-106；GLOBAL〈一〉「時間戳只寫已發生的分鐘」）：
    #     「## 最新（席 MM-DD HH:MM）」與 frontmatter「更新」不得晚於檔案寫入時間（容許 2 分鐘；HH:Mx 的 x 當 0）
    try:
        _mt = _dt.datetime.fromtimestamp(p.stat().st_mtime)
        _stamps = []
        _mh = re.search(r'^## 最新[（(][^）)\n]*?(\d{1,2})-(\d{1,2})\s+(\d{1,2})[:：](\d)([\dx])', body, flags=re.M)
        if _mh:
            _mo, _d, _h, _m1, _m2 = _mh.groups()
            _stamps.append(('最新', _dt.datetime(_mt.year, int(_mo), int(_d), int(_h), int(_m1) * 10 + (0 if _m2 == 'x' else int(_m2)))))
        _up = fm.get('更新')
        if _up:
            _u = _up if isinstance(_up, _dt.datetime) else _dt.datetime.fromisoformat(str(_up))
            if _u.tzinfo is not None:
                _u = _u.astimezone().replace(tzinfo=None)
            _stamps.append(('更新', _u))
        for _k, _ts in _stamps:
            if (_ts - _mt).days > 180:
                _ts = _ts.replace(year=_ts.year - 1)
            if (_ts - _mt).total_seconds() > 120:
                add('CARD_TIME_FUTURE', '卡上時間只寫已發生的分鐘：「' + _k + '」不晚於檔案寫入時間（GLOBAL〈一〉）', _k + ' ' + _ts.strftime('%m-%d %H:%M') + ' > 寫入 ' + _mt.strftime('%m-%d %H:%M'))
    except (ValueError, OSError, TypeError):
        pass
    # (2) CARD_HOT_DONE（P&R-School-Heron-108；R131L158、R131L180、R131L191）：非常駐卡在 hot，
    #     「進度」全 true，或 frontmatter「已批」列了段落（已批的段落回 domain 原卷，hot 只留還要 Arthur 做的）
    if '/human/hot/' in str(p) and not fm.get('常駐'):
        _pg = fm.get('進度')
        if isinstance(_pg, dict) and _pg and all(v is True for v in _pg.values()):
            add('CARD_HOT_DONE', '進度全做完的卡離開 hot（收回 domain 原卷，Main 副本改 Accepted）', '進度 ' + str(len(_pg)) + '/' + str(len(_pg)) + ' true')
        _gr = fm.get('已批') or []
        if isinstance(_gr, str):
            _gr = [_gr]
        if _gr:
            add('CARD_HOT_DONE', '已批的段落併回 domain 原卷，hot 只留還要 Arthur 做的段落', '已批：' + '、'.join(str(x) for x in _gr)[:40])
    # (3) CARD_SELF_CONTAINED（School-Heron 12-06 23:58 提議、P&R-School-Heron-102 泛化）：
    #     卷面引用讀者畫面外的內容（同第 N 段、照第 N 題、上次那題），讀者要捲動找原題；歷史段與「」引號內不算
    _hz = re.search(r'^## (歷史|先前)', body, flags=re.M)
    _live = re.sub(r'「[^」]*」', '', _strip_fences(body[:_hz.start()] if _hz else body))
    _sc = re.search(r'(同|見|參考|參見)\s*第\s*[0-9０-９一二三四五六七八九十]+\s*(段|節|部分)|同\s*第\s*[0-9０-９一二三四五六七八九十]+\s*題|上次那題|同上題', _live)
    if _sc:
        add('CARD_SELF_CONTAINED', '每段自帶原題與作答；不寫「同第 N 段」「上次那題」叫讀者回頭找', _sc.group(0))
    # CARD_DUP_INCIDENT（PO-Heron 12-08 08:48；Arthur 12-08 08:47「同樣的incident應該要stack進已有的(所以新的在上面)」，bh.mem 1000008294）：
    # hot 裡任兩張卡的工作包去掉括號裡的時間後相同 → 應該疊成一張（感測器走 .bh/scripts/po/hot_incident.py）
    _hotroot = p.parent if (p.parent.name == 'hot' and p.parent.parent.name == 'human') else (
        p.parent.parent if (p.parent.parent.name == 'hot' and p.parent.parent.parent.name == 'human') else None)
    if _hotroot is not None:
        # CARD_HOT_PLACE（PO-Heron p1209；Arthur 12-09 16:01「阿你東西先歸進該去的地方 現在要分卷卡slide了」）：
        # hot 分 卷／card／slides，根目錄不放卡；判斷規則在 .bh/scripts/po/hot_place.py
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from hot_place import place as _hot_place
            _want = _hot_place(p)
            _at = '根目錄' if p.parent == _hotroot else p.parent.name
            if _at != _want:
                add('CARD_HOT_PLACE', 'hot 分三個子資料夾：卷放 hot/卷/、單張卡放 hot/card/、投影片（role: slides）放 hot/slides/，根目錄不放卡', f'在 {_at}，應在 {_want}/')
        except ImportError:
            pass
        _me = _dup_key(fm.get('工作包') or p.stem)
        if _me:
            _twins = []
            for q in sorted(q for d in [_hotroot] + [x for x in _hotroot.iterdir() if x.is_dir() and not x.name.startswith('.')] for q in d.glob('*.md')):
                if q == p or '.sync-conflict' in q.name:
                    continue
                try:
                    _qfm, _ = _frontmatter(q.read_text(encoding='utf-8'))
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
                if _dup_key(_qfm.get('工作包') or q.stem) == _me:
                    _twins.append(q.stem)
            if _twins:
                add('CARD_DUP_INCIDENT', '同一件事 hot 只留一張卡：新的疊進已有那張的「最新」，舊的最新移到「歷史」最上面，重複卡撤至該卡所屬 Work 根目錄的 _to_delete/（R131L194）', '同名：' + '、'.join(t[:40] for t in _twins[:3]))
    _unproc = {b['actual'].split('@')[0] for b in bad if b['clause'] == 'CARD_ANSWER_UNPROCESSED'}
    bad = [b for b in bad if not (b['clause'] == 'CARD_INPUT_NOT_CLEARED' and b['actual'] in _unproc)]
    return bad


_DUP_TIME = re.compile(r'\d{1,2}-\d{1,2}(?:[ T]\d{1,2}[-:：]\d{2})?|\d{1,2}[:：]\d{2}')


def _dup_key(title):
    """工作包去掉括號裡的時間（12-08 01-25、11-30、19:21…）；括號只剩空白就整個拿掉。"""
    t = str(title or '').strip()
    t = re.sub(r'[（(]([^（）()]*)[）)]', lambda m: (lambda r: '' if not r.strip(' ，、,') else '（' + r.strip() + '）')(_DUP_TIME.sub('', m.group(1))), t)
    return re.sub(r'\s+', ' ', t).strip()


def recent_cards(writer, hours=24.0):
    cut = time.time() - hours * 3600
    for p in HUMAN.glob('*/*.md'):
        if '.sync-conflict' in p.name or p.stat().st_mtime < cut:
            continue
        try:
            fm, _ = _frontmatter(p.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError):
            continue
        if str(fm.get('writer', '')).strip() == writer:
            yield p


def main(argv):
    if argv[:1] == ['--writer']:
        hours = float(argv[argv.index('--hours') + 1]) if '--hours' in argv else 24.0
        paths = list(recent_cards(argv[1], hours))
    else:
        paths = [Path(a) for a in argv]
    bad = [b for p in paths for b in lint_card(p)]
    for b in bad:
        print(json.dumps(b, ensure_ascii=False))
    print('CARD_LINT', 'PASS' if not bad else f'FAIL {len(bad)}', f'cards={len(paths)}')
    return 0 if not bad else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
