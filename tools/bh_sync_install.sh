#!/usr/bin/env bash
# 在一個 BH 節點上安裝事件觸發的同步：WORK_ROOT=<該節點的 Work> bash bh_sync_install.sh
# 監看的檔案一變動，systemd 就跑 bh_sync.sh（只有主節點會推送）。新增席位後重跑一次本腳本，把新的 P&R 帳加進監看。
set -euo pipefail
WORK_ROOT="${WORK_ROOT:-$HOME/Work}"
BASE="$HOME/.local/share/bh-portfolio-sync"
mkdir -p "$BASE"
[ -d "$BASE/Portfolio/.git" ] || git clone -q git@github.com:arthur0824hao/Portfolio.git "$BASE/Portfolio"
git -C "$BASE/Portfolio" pull -q --ff-only
U="$HOME/.config/systemd/user"; mkdir -p "$U"
cat > "$U/bh-portfolio-sync.service" <<UNIT
[Unit]
Description=Sync sanitized BH status to Portfolio (pushes only on the primary node)
[Service]
Type=oneshot
Environment=WORK_ROOT=$WORK_ROOT
ExecStart=/usr/bin/env bash $BASE/Portfolio/tools/bh_sync.sh
UNIT
{
  echo "[Unit]"; echo "Description=Watch BH sources for Portfolio sync"
  echo "[Path]"
  for f in "$WORK_ROOT/Obsidian/BH/Harness/current.json" \
           "$WORK_ROOT/.bh/Thread/.cluster/PRIMARY.json" \
           "$WORK_ROOT/.bh/Loom&Weave/blocked-looms/RELEASED.jsonl" \
           "$WORK_ROOT/.bh/Loom&Weave/blocked-looms" \
           "$WORK_ROOT/.bh/state/harness-guard.jsonl" \
           "$WORK_ROOT"/Obsidian/BH/agent/*/PR.md; do
    [ -e "$f" ] && echo "PathChanged=$f"
  done
  echo "[Install]"; echo "WantedBy=default.target"
} > "$U/bh-portfolio-sync.path"
systemctl --user daemon-reload
systemctl --user enable --now bh-portfolio-sync.path
systemctl --user is-active bh-portfolio-sync.path
grep -c PathChanged "$U/bh-portfolio-sync.path"
