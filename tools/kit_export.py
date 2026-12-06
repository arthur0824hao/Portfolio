#!/usr/bin/env python3
"""把 starter kit 需要的原始碼，照原本的資料夾結構匯出到 starter-kit/src/，逐檔去識別化。

清單：starter-kit/closure.txt，一行一個路徑：
  相對路徑      → 相對 WORK_ROOT，匯出到 src/work/<路徑>
  ~/ 開頭       → 相對家目錄，匯出到 src/home/<路徑>
  # 開頭為註解

每個檔先過 bh_sync.rewrite（換代稱），再過 bh_export.scan（金鑰、email、私人姓名、內部主機…）。
starter-kit/overrides/ 底下有同路徑的檔（work/… 或 home/…）時，用 override 取代原檔，
給「原檔含私人值、要換成範本」的情況。override 一樣要過掃描。

有任何一個檔缺檔或掃描命中，就整批失敗（退出碼 1），並在 starter-kit/EXPORT-REPORT.md 列出檔名與原因：
閉包少一個檔，kit 就起不來，所以不像 bh/ 那樣略過了事。

用法：WORK_ROOT=~/Work python3 tools/kit_export.py [Portfolio 根目錄]
"""
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import bh_export  # noqa: E402
import bh_sync  # noqa: E402

TEXT_EXT = bh_export.TEXT_EXT | {".cfg", ".ini", ".sql", ".service", ".timer", ".example", ""}


def resolve(line, work, home):
    if line.startswith("~/"):
        return home / line[2:], Path("home") / line[2:]
    return work / line, Path("work") / line


def main(root):
    root = Path(root).resolve()
    kit = root / "starter-kit"
    work = Path(os.environ.get("WORK_ROOT") or Path.home() / "Work")
    home = Path.home()
    lines = [l.strip() for l in (kit / "closure.txt").read_text(encoding="utf-8").splitlines()]
    lines = [l for l in lines if l and not l.startswith("#")]
    out = kit / "src"
    staged = kit / ".src.new"
    if staged.exists():
        shutil.rmtree(staged)
    ok, bad = [], []
    for line in lines:
        src, rel = resolve(line, work, home)
        ov = kit / "overrides" / rel
        if ov.is_file():
            src = ov
        if not src.is_file():
            bad.append((str(rel), "缺檔"))
            continue
        if src.suffix not in TEXT_EXT:
            bad.append((str(rel), "非文字檔"))
            continue
        try:
            text = src.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            bad.append((str(rel), "不是 UTF-8"))
            continue
        text = bh_sync.rewrite(text)
        hits = bh_export.scan(text, bh_sync.clean)
        if hits:
            bad.append((str(rel), "掃描命中：" + "、".join(hits) + "（請放 override）"))
            continue
        dst = staged / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(text, encoding="utf-8")
        if os.access(src, os.X_OK):
            dst.chmod(0o755)
        ok.append(str(rel))
    rep = ["# starter kit 匯出報告（自動產生）", "", f"清單 {len(lines)} 個檔，匯出 {len(ok)}，失敗 {len(bad)}。", ""]
    rep += [f"- `{n}`：{why}" for n, why in bad] or ["全部匯出。"]
    text = bh_sync.rewrite("\n".join(rep) + "\n")
    (kit / "EXPORT-REPORT.md").write_text(text, encoding="utf-8")
    if bad:
        shutil.rmtree(staged, ignore_errors=True)
        print(f"kit_export: FAIL {len(bad)}/{len(lines)}（見 starter-kit/EXPORT-REPORT.md）")
        return 1
    if out.exists():
        shutil.rmtree(out)
    staged.rename(out)
    print(f"kit_export: OK {len(ok)} files")
    return 0


if __name__ == "__main__":
    bh_sync._require_private()
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
