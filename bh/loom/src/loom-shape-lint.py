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

def return_preflight(path):
    """A v2 return preserves original PACKAGE bytes. See thread-inbox-wag._return_identity."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as archive:
            for info in archive.infolist():
                if info.filename.count('/') > 1 or info.filename.split('/')[-1] != 'PACKAGE.json':
                    continue
                if info.file_size > 8 * 1024 * 1024:
                    return 'RETURN_ORIGINAL_HEADER_OVERSIZE'
                header = json.loads(archive.read(info))
                if isinstance(header, dict) and header.get('schema') == 'bh/package/v2':
                    owner = header.get('owner_goose')
                    if not isinstance(owner, str) or not owner.strip():
                        return 'RETURN_PACKAGE_OWNER_MISSING'
    except (OSError, ValueError, RuntimeError, zipfile.BadZipFile):
        return 'RETURN_PACKAGE_UNREADABLE'
    return None

bad = 0
for p in sys.argv[1:]:
    r = lsl.lint_path(p)
    summary = lsl.summary_zh(r)
    failure = return_preflight(p) if r['state'] != 'GATE' else None
    if failure:
        detail = ('回件會因缺少 owner_goose 被拒收。請在原始 PACKAGE.json 填入負責收件的席位，再重新封裝。'
                  if failure == 'RETURN_PACKAGE_OWNER_MISSING' else '無法驗證回件所需的原始封包標頭。')
        r['state'] = 'GATE'
        r['counts']['GATE'] += 1
        r['rules_hit'] = [*r['rules_hit'], failure]
        r['items'] = [*r['items'], dict(rule=failure, severity='GATE', file='PACKAGE.json', detail=detail)]
        summary = (summary + ' ' + detail).strip()
    # 共用機常駐預算（PO-Heron 12-08 13:16；resident-budget-lint.py）：常駐裝到共用機前先算掃描量、NFS、nice、停用旗標。
    try:
        if any(i.get('rule') == 'R1' for i in r['items']):  # Weaver 2.5.189 起 intake 自己有 R1，不重複判
            raise StopIteration
        import importlib.util as _ilu
        _sp = _ilu.spec_from_file_location('rbl', pathlib.Path(__file__).with_name('resident-budget-lint.py'))
        _rbl = _ilu.module_from_spec(_sp); _sp.loader.exec_module(_rbl)
        rb = _rbl.lint(p)
    except StopIteration:
        rb = {'state': 'PASS', 'items': []}
    except Exception as e:  # lint 本身壞掉不擋件，但要看得到
        rb = {'state': 'WARN', 'items': [dict(rule='RESIDENT_BUDGET_LINT_ERROR', severity='WARN', detail=repr(e)[:200])]}
    for i in rb['items']:
        r['items'] = [*r['items'], dict(rule=i['rule'], severity=i['severity'], file='RESIDENT.json', detail=i['detail'])]
        if i['severity'] == 'GATE':
            r['state'] = 'GATE'; r['counts']['GATE'] += 1
            r['rules_hit'] = [*r['rules_hit'], i['rule']]
            summary = (summary + ' 共用機常駐預算：' + i['detail']).strip()
        else:
            r['warnings'] = [*r['warnings'], i['rule']] if isinstance(r.get('warnings'), list) else r.get('warnings')
    bad += r['state'] == 'GATE'
    print(json.dumps({'package': p, 'release': cur['release_id'][:12], 'state': r['state'], 'rules_hit': r['rules_hit'], 'counts': r['counts'],
                      'warnings': r['warnings'], 'summary': summary, 'items': [{k: i.get(k) for k in ('rule', 'severity', 'detail', 'file', 'line')} for i in r['items']]}, ensure_ascii=False))
sys.exit(1 if bad else 0)
