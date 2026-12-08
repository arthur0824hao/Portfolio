#!/bin/bash
# PO-Heron 2026-11-22：每分鐘搬 hot 卡（hot-mover）＋重算 panel（cold-panel→seat-panels，5 分鐘內不重算）。
# Arthur 自己在 node-a 的 Ubuntu 跑：bash ~/Work/.bh/scripts/po/install-panel-timer.sh
# 還原：systemctl --user disable --now bh-panel-refresh.timer
set -e
python3 "${WORK_ROOT:-$HOME/Work}/.bh/scripts/po/resident_guard.py" --host "$(hostname -s)" --id bh-panel-refresh --source po/install-panel-timer.sh >/dev/null || { echo "resident_guard GATE：bh-panel-refresh 未寫入（共用機常駐要 Arthur 核准）" >&2; exit 1; }  # resident_guard（PO-Heron 12-08 13:28）
D=~/.config/systemd/user; mkdir -p $D
cat > $D/bh-panel-refresh.service <<UNIT
[Unit]
Description=BH hot 卡搬移＋panel 重算（PO-Heron）
[Service]
Type=oneshot
WorkingDirectory=%h/Work
ExecStart=/usr/bin/python3 %h/Work/.bh/scripts/po/hot-mover.py
ExecStart=/usr/bin/python3 %h/Work/.bh/scripts/po/cold-panel.py
TimeoutStartSec=170
UNIT
cat > $D/bh-panel-refresh.timer <<UNIT
[Unit]
Description=每分鐘跑 bh-panel-refresh
[Timer]
OnBootSec=90
OnUnitActiveSec=60
[Install]
WantedBy=timers.target
UNIT
systemctl --user daemon-reload
systemctl --user enable --now bh-panel-refresh.timer
systemctl --user list-timers bh-panel-refresh.timer --no-pager
