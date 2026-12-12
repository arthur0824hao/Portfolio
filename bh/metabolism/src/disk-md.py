"""Local volume status. No old remote results relabelled with a new timestamp."""
from pathlib import Path
import runpy,socket
cfg=runpy.run_path(str(Path(__file__).with_name('disk.py')))
r=cfg['sample'](socket.gethostname(),Path('/proc/self/mountinfo').read_text())
print('# 本機磁碟用量\n')
print(r['host'],r['at'])
for path,v in r['fs'].items():
    print(f"\n{path} 這顆磁碟已使用 {v['device_pct']}%。一般帳號可用 {v['free_gb']} GiB，按可分配容量計已使用 {v['used_pct']}%。")
print('\n不含分帳估計。個人用量、移存與釋放的數字見 [[BH 重建 19｜節點與磁碟]]。')
