"""指標倒退防護測例（PO-Heron r1672，PR-PO-Heron-432）：看過的舊指標檔回流要蓋回；新 request_id 的回滾照做。"""
import importlib.util, json, os, pathlib, sys, tempfile
HERE = pathlib.Path(__file__).resolve().parent
fail = 0
def check(n, ok, info=''):
    global fail; print('PASS' if ok else 'FAIL', n, '' if ok else info); fail += not ok
def load(work):
    os.environ['WORK_ROOT'] = str(work)
    sp = importlib.util.spec_from_file_location('hmr', HERE.parent / 'harness-mirror.py'); m = importlib.util.module_from_spec(sp); sp.loader.exec_module(m)
    m.is_primary = lambda: True; m.residue = lambda *a, **k: []; m.metrics = lambda *a, **k: {}
    return m
def setup(rid_back, state_back=True):
    w = pathlib.Path(tempfile.mkdtemp()); H = w / 'Obsidian/BH/Harness'
    A, Bv = 'A' * 64, 'B' * 64
    for r, txt in ((A, 'a'), (Bv, 'b')):
        (H / 'revisions' / r / 'GLOBAL').mkdir(parents=True); (H / 'revisions' / r / 'GLOBAL/GLOBAL.md').write_text(txt)
    (H / 'revisions' / Bv / 'REVISION.json').write_text(json.dumps({'parents': [A]}))
    (H / 'GLOBAL').mkdir(); (H / 'GLOBAL/GLOBAL.md').write_text('b')
    m = load(w)
    L = H / '.selected-cache/mirror-last'; L.mkdir(parents=True)
    (L / 'current.json').write_text(json.dumps({'revision': Bv, 'request_id': 'rid-B'}))
    (L / 'pointer-history.jsonl').write_text(json.dumps({'request_id': 'rid-A'}) + '\n' + json.dumps({'request_id': 'rid-B'}) + '\n')
    st = {'revision': Bv, 'at': '2026-12-03T22:14:00+08:00', 'files': m.tree(H / 'revisions' / Bv)}
    (L / 'mirror.json').write_text(json.dumps(st))
    (H / 'current.json').write_text(json.dumps({'revision': A, 'request_id': rid_back}))
    m.STATE.write_text(json.dumps(dict(st, revision=A, files=m.tree(H / 'revisions' / A))) if state_back else json.dumps(st))  # 狀態檔也一起回流
    sys.argv = ['harness-mirror.py']; m.main()
    return H
H = setup('rid-A')
check('看過的舊指標回流（連狀態檔）：蓋回上次發版', json.loads((H / 'current.json').read_text())['revision'] == 'B' * 64, (H / 'current.json').read_text())
check('外層保持新版內容', (H / 'GLOBAL/GLOBAL.md').read_text() == 'b')
check('每輪紀錄有寫', (H / '.selected-cache/mirror-last/run-log.jsonl').exists())
H = setup('rid-rollback-new', state_back=False)
check('新 request_id 的回滾：照回滾', json.loads((H / 'current.json').read_text())['revision'] == 'A' * 64)
check('回滾時外層跟著換', (H / 'GLOBAL/GLOBAL.md').read_text() == 'a')
sys.exit(1 if fail else 0)
