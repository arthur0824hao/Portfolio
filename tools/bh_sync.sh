#!/usr/bin/env bash
# 由 bh_sync_install.sh 裝的 systemd path unit 觸發：BH 的規則版本、主節點、P&R 帳或放行收據一有變動就跑。
# 每個節點都裝；只有 PRIMARY.json 指定的主節點真的推送，主節點換人就自動換它推。
set -euo pipefail
WORK_ROOT="${WORK_ROOT:-$HOME/Work}"; export WORK_ROOT
REPO="${PORTFOLIO_DIR:-$HOME/.local/share/bh-portfolio-sync/Portfolio}"
exec 9>"$REPO/../bh_sync.lock"; flock -n 9 || { echo "already running"; exit 0; }

primary=$(python3 -c "
import json,socket,sys
d=json.load(open(sys.argv[1]))
me=socket.gethostname()
names=[n for n,m in (d.get('members') or {}).items() if m.get('host')==me or n==me]
print('yes' if d.get('primary') in names else 'no:'+str(d.get('primary')))" "$WORK_ROOT/.bh/Thread/.cluster/PRIMARY.json")
if [ "$primary" != "yes" ]; then echo "not primary ($primary)"; exit 0; fi

cd "$REPO"
git pull --ff-only -q
python3 -B tools/bh_sync.py . > "$REPO/../bh_sync.last.json"
python3 -B tools/sanitize_check.py . > "$REPO/../bh_sync.scan.txt" || { echo "sanitize failed"; cat "$REPO/../bh_sync.scan.txt"; exit 1; }
git add bh/live
if git diff --cached --quiet; then echo "no change"; exit 0; fi
# 只有「最後更新」那行變動就不提交
n=$(git diff --cached -U0 | grep -E '^[-+]' | grep -Ev '^(\+\+\+|---)' | grep -cv '最後更新' || true)
if [ "$n" = "0" ]; then git reset -q; git checkout -q -- bh/live; echo "timestamp only"; exit 0; fi
git -c user.name=arthur0824hao -c user.email=arthur0824hao@users.noreply.github.com commit -qm "bh/live: sync from $(hostname) $(date +%F_%H%M)"
git push -q origin HEAD:main
echo "pushed $(git rev-parse --short HEAD)"
