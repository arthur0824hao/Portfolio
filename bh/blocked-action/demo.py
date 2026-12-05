# 重新編寫的示範，不是產品原碼
"""被擋的動作：不重試、不繞路，打包交給人審，人放行才執行。

    python demo.py

全程在暫存資料夾裡跑，不動到任何真實檔案。
"""
import hashlib
import io
import json
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path


class Blocked(Exception):
    """系統或平台拒絕了這個動作。"""


def attempt(action):
    """代理照常執行；被拒絕就丟 Blocked，原始錯誤訊息照留。"""
    try:
        return action["run"]()
    except PermissionError as e:
        raise Blocked(str(e)) from e


def package(inbox, seat, action, message):
    """把被擋的動作打包：BLOCKED.json 給機器讀，README.md 三行給人讀。"""
    record = {
        "schema": "bh/blocked-loom/v1",
        "seat": seat,
        "at": datetime.now().isoformat(timespec="seconds"),
        "action": action["what"],
        "tool": action["tool"],
        "block_message_raw": message,
        "not_retried": True,
    }
    readme = "\n".join([
        f"- 要做的事：{action['what']}",
        f"- 為什麼：{action['why']}",
        f"- 會動到：{action['touches']}",
    ])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("BLOCKED.json", json.dumps(record, ensure_ascii=False, indent=2))
        z.writestr("README.md", readme)
    data = buf.getvalue()
    sha12 = hashlib.sha256(data).hexdigest()[:12]
    path = inbox / f"{seat}-{action['slug']}-{sha12}.zip"
    if not path.exists():  # 同名就是同內容，不覆寫
        path.write_bytes(data)
    return path


def review(path):
    """人審查時看到的內容。"""
    with zipfile.ZipFile(path) as z:
        return z.read("README.md").decode("utf-8")


def release(path, queue, receipts, who):
    """人放行：包移到執行佇列，留一筆收據。"""
    target = queue / path.name
    shutil.move(str(path), target)
    with open(receipts, "a", encoding="utf-8") as f:
        f.write(json.dumps({"file": path.name, "moved_by": who}, ensure_ascii=False) + "\n")
    return target


def decline(path, declined):
    """人不放行：包移到 declined/，不執行。"""
    declined.mkdir(exist_ok=True)
    return shutil.move(str(path), declined / path.name)


def main():
    root = Path(tempfile.mkdtemp(prefix="bh-blocked-demo-"))
    inbox, queue = root / "blocked", root / "queue"
    inbox.mkdir()
    queue.mkdir()

    def remove_old_dir():
        raise PermissionError("拒絕不符權限的操作")

    action = {
        "slug": "remove-old-worktree",
        "what": "刪掉已經不用的舊工作目錄",
        "why": "規則要求工作目錄用完就收",
        "touches": "只有這一個目錄，裡面沒有未提交的改動",
        "tool": "rm -r ~/worktrees/old-branch",
        "run": remove_old_dir,
    }

    print("1. 代理執行：", action["tool"])
    try:
        attempt(action)
    except Blocked as e:
        print("   被拒絕：", e)
        print("   不重試，也不換別的方法硬做。")
        pkg = package(inbox, "Portal-Heron", action, str(e))
        print("2. 打包交給人：", pkg.name)

    print("3. 人審查時看到：")
    for line in review(pkg).splitlines():
        print("  ", line)

    # 這裡示範兩種結果；實際上由人決定走哪一條。
    copy = pkg.with_name("copy-" + pkg.name)
    shutil.copy(pkg, copy)
    moved = release(pkg, queue, root / "RELEASED.jsonl", "Arthur")
    print("4a. 放行：移到", moved.parent.name + "/", "，收據", (root / "RELEASED.jsonl").read_text(encoding="utf-8").strip())
    decline(copy, inbox / "declined")
    print("4b. 不放行：移到 blocked/declined/，不執行")

    shutil.rmtree(root)


if __name__ == "__main__":
    main()
