#!/usr/bin/env python3
"""檢查書 harness-aligned：本機 Harness current.json revision 是否等於主節點的（相同 0、不同 1、讀不到主節點就不印→檢查書記 unparsable）。PO-Heron r1690"""
import json, os, re, socket, subprocess
from pathlib import Path
W = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
pj = json.loads((W / ".bh/Thread/.cluster/PRIMARY.json").read_text(encoding="utf-8"))
me = socket.gethostname().split(".")[0].lower(); prim = pj["primary"]
mine = json.loads((W / "Obsidian/BH/Harness/current.json").read_text(encoding="utf-8"))["revision"]
if prim == me:
    print(0); raise SystemExit
wr = pj["members"][prim]["work_root"]
r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", prim, "cat %s/Obsidian/BH/Harness/current.json" % wr], capture_output=True, text=True, timeout=20)
m = re.search(r'"revision":\s*"([0-9a-f]+)"', r.stdout)
if m:
    print(0 if m.group(1) == mine else 1)
