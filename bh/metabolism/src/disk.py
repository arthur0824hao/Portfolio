"""各機磁碟狀況：量 Obsidian 各庫（含被同步排除的資料夾）與 .bh/TEMP，寫 JSON。只讀。
Arthur 12-01 被擋卡其他「你的panel加個各機磁碟狀況好了」。用法：python3 disk.py <host>"""
import concurrent.futures, json, os, shutil, socket, subprocess, sys, time
W = os.path.join(os.path.expanduser('~'), 'Work'); QUICK = '--quick' in sys.argv; args_ = [x for x in sys.argv[1:] if x != '--quick']; host = args_[0] if args_ else socket.gethostname()
OB = os.path.join(W, 'Obsidian')
targets = {}
for v in sorted(os.listdir(OB)) if os.path.isdir(OB) else []:
    p = os.path.join(OB, v)
    if os.path.isdir(p) and not v.startswith('.'):
        targets['Obsidian/' + v] = p
for extra in (os.path.join('Obsidian', 'BH', '.bh'), os.path.join('Obsidian', 'BH', 'TEMP'), os.path.join('Obsidian', 'BH', 'Portal'), os.path.join('.bh', 'TEMP'), os.path.join('.bh', 'Metabolism', 'cold')):
    p = os.path.join(W, extra)
    if os.path.isdir(p): targets[extra.replace(os.sep, '/')] = p
def du(p):
    t0 = time.time()
    try:
        q = subprocess.run(['du', '-sk', p], capture_output=True, text=True, timeout=90)
        kb = int(q.stdout.split()[0]); return {'gb': round(kb / 1048576, 2), 'sec': round(time.time() - t0, 1)}
    except subprocess.TimeoutExpired:
        return {'gb': None, 'note': '超過 90 秒沒量完'}
    except Exception as e:
        return {'gb': None, 'note': type(e).__name__}
prev_ = os.path.join(W, '.bh', 'TEMP', 'PO-Heron', 'disk', host + '.json')
if QUICK:
    try: res = json.load(open(prev_, encoding='utf-8')).get('dirs', {})
    except Exception: res = {}
else:
    with concurrent.futures.ThreadPoolExecutor(4) as ex:
        res = dict(zip(targets, ex.map(du, targets.values())))
fs = {}
for name, p in (('Work', W), ('Obsidian', os.path.realpath(OB))):
    try:
        u = shutil.disk_usage(p); fs[name] = {'total_gb': round(u.total / 2**30), 'free_gb': round(u.free / 2**30), 'used_pct': round(100 * (u.total - u.free) / u.total)}
    except Exception as e:
        fs[name] = {'note': type(e).__name__}
out = {'host': host, 'at': time.strftime('%Y-%m-%d %H:%M'), 'fs': fs, 'dirs': res, 'quick': QUICK}
d = os.path.join(W, '.bh', 'TEMP', 'PO-Heron', 'disk'); os.makedirs(d, exist_ok=True)
open(os.path.join(d, host + '.json'), 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=1))
print(json.dumps(out, ensure_ascii=False))
