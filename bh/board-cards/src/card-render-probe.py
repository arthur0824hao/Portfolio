#!/usr/bin/env python3
"""卡片 meta-bind 實際渲染探測（PO-Heron r1541；Arthur 11-25 09:29 WB「drift: 這個metabbind寫法會導致異常顯示」）。
card-lint 只看文字，看不到畫面；本工具經 Obsidian CLI 在 node-a.window 的 Obsidian 以 Live Preview 開每張卡，
量 multiSelect 選項數、textArea 是否出現、有無 Meta Bind 錯誤。
用法：card-render-probe.py --card <human/hot/卡.md> [--card ...]（一次最多 3 張）
警告：11-25 10:47 一次開 10 張時 node-a.window 的 Obsidian 視窗重載（推測是本工具造成），所以改成一張一張開、最多 3 張、每張之間停 3 秒，不做全庫掃描。
輸出：每張一行 JSON；有 meta-bind 區塊卻量到 0 個選項或錯誤的，結尾 FAIL 並 rc=1。"""
import json, subprocess, sys, argparse, pathlib, re
ap = argparse.ArgumentParser(); ap.add_argument('--card', action='append', required=True); ap.add_argument('--dir', nargs='*', default=[])
ap.add_argument('--writer'); a = ap.parse_args()
root = pathlib.Path.home() / 'Work/Obsidian/Main'
paths = [c for c in a.card][:3]
for d in a.dir:
    for f in sorted((root / d).glob('*.md')):
        t = f.read_text(errors='ignore')
        if 'INPUT[multiSelect' not in t: continue
        if a.writer and not re.search(r'^writer:\s*' + re.escape(a.writer) + r'\s*$', t, re.M): continue
        paths.append(str(f.relative_to(root)))
JS = ("(async()=>{const ps=%s;const out=[];for(const p of ps){const f=app.vault.getAbstractFileByPath(p);if(!f){out.push({p,err:'nofile'});continue;}"
      "const leaf=app.workspace.getLeaf(true);await leaf.openFile(f,{state:{mode:'source',source:false}});await new Promise(r=>setTimeout(r,1800));"
      "const el=leaf.view.containerEl;const w=el.querySelector('.mb-input-type-multiSelect');"
      "out.push({p,opts:el.querySelectorAll('.mb-select-input-element').length,h:w?Math.round(w.getBoundingClientRect().height):-1,"
      "ta:!!el.querySelector('.mb-input-type-textArea'),err:(el.querySelector('.mb-error')||{}).textContent||null});leaf.detach();}"
      "return JSON.stringify(out);})()")
res = []; bad = 0
import time
for i in range(0, len(paths), 1):
    chunk = paths[i:i + 1]
    time.sleep(3)
    r = subprocess.run([str(pathlib.Path.home() / '.local/bin/obsidian'), 'vault=Main', 'eval', 'code=' + JS % json.dumps(chunk, ensure_ascii=False)],
                       capture_output=True, text=True, timeout=90)
    raw = r.stdout.strip()
    raw = raw[raw.rfind('=> ') + 3:] if '=> ' in raw else raw
    if not raw.startswith('['):
        print(json.dumps({'chunk': i, 'eval_error': (raw + r.stderr)[:300]}, ensure_ascii=False)); bad += len(chunk); continue
    res += json.loads(raw)
for x in res:
    ok = x.get('opts', 0) > 0 and not x.get('err') and x.get('h', -1) > 20
    bad += 0 if ok else 1
    print(json.dumps({**x, 'ok': ok}, ensure_ascii=False))
print(f"{'PASS' if bad == 0 else 'FAIL'} {len(paths) - bad}/{len(paths)}")
sys.exit(1 if bad else 0)
