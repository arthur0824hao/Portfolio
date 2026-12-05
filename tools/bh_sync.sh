#!/usr/bin/env bash
# 每天由 BH 主機的 systemd user timer 執行：拉最新、重算 bh/live/、掃描、有變動才提交推送。
set -euo pipefail
REPO="${PORTFOLIO_DIR:-$HOME/.local/share/bh-portfolio-sync/Portfolio}"
cd "$REPO"
git pull --ff-only -q
python3 -B tools/bh_sync.py . > /tmp/bh_sync.last.json
python3 -B tools/sanitize_check.py . > /tmp/bh_sync.scan.txt || { echo "sanitize failed"; cat /tmp/bh_sync.scan.txt; exit 1; }
git add bh/live
if git diff --cached --quiet; then echo "no change"; exit 0; fi
# 只有「最後更新」那行變動就不提交
n=$(git diff --cached -U0 | grep -E '^[-+]' | grep -Ev '^(\+\+\+|---)' | grep -cv '最後更新' || true)
if [ "$n" = "0" ]; then git reset -q; echo "timestamp only"; exit 0; fi
git -c user.name=arthur0824hao -c user.email=arthur0824hao@users.noreply.github.com commit -qm "bh/live: daily sync $(date +%F)"
git push -q origin HEAD:main
echo "pushed $(git rev-parse --short HEAD)"
