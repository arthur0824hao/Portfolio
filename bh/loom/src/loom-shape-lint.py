#!/usr/bin/env python3
"""loom-shape-lint：寫件席交付前自檢（CONTRACTS/LOOM-SHAPE-LINT 的 L1–L8＋S1）。
直接呼叫現行 Weaver release 的 cockpit/loom_shape_lint.py（與 Weaver intake 同一份程式），不另寫一份規則。
用法：loom-shape-lint.py <package.zip> [...]　輸出每包一行 JSON；任一包 GATE 時 exit 1。
PO-Heron r1653（Study-Heron 0af70a85f331 問「LOOM-SHAPE-LINT 的可執行入口」：原本只有合約與 Weaver 內部模組，沒有寫件席可跑的入口）。"""
import json, pathlib, sys
W = pathlib.Path(__file__).resolve().parents[3]
# 讀 Weaver 入口實際用的 resident 選版（~/.local/share/bh-weaver/resident/CURRENT.json），與 intake 同一份 lint；
# .bh/Weaver/CURRENT.json 自 10-12 停在 c1644ecc，只在 resident 不存在時退用（PO-Finch f0385496c93a／82f27f534054，PO-Heron r1645）。
_res = pathlib.Path.home() / '.local/share/bh-weaver/resident/CURRENT.json'
if _res.exists():
    cur = json.loads(_res.read_text())
    cockpit = pathlib.Path(cur['entry']).parent / 'cockpit'
else:
    cur = json.loads((W / '.bh/Weaver/CURRENT.json').read_text())
    cockpit = W / '.bh/Weaver' / cur['path'] / 'cockpit'
sys.path.insert(0, str(cockpit))
import loom_shape_lint as lsl  # noqa: E402
if len(sys.argv) < 2:
    sys.exit('usage: loom-shape-lint.py <package.zip> [...]')
bad = 0
for p in sys.argv[1:]:
    r = lsl.lint_path(p)
    bad += r['state'] == 'GATE'
    print(json.dumps({'package': p, 'release': cur['release_id'][:12], 'state': r['state'], 'rules_hit': r['rules_hit'], 'counts': r['counts'],
                      'warnings': r['warnings'], 'summary': lsl.summary_zh(r), 'items': [{k: i.get(k) for k in ('rule', 'severity', 'detail', 'file', 'line')} for i in r['items']]}, ensure_ascii=False))
sys.exit(1 if bad else 0)
