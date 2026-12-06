#!/usr/bin/env python3
"""公開前掃描：找金鑰、連線密碼、私人路徑與內部主機名稱。有命中就以非零結束。

用法：python tools/sanitize_check.py [根目錄]
"""
import os
import re
import sys

PATTERNS = {
    "private-key-block": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "discord-token": r"[MNO][A-Za-z0-9_-]{23,25}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,38}",
    "github-token": r"\b(gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,})",
    "openai-like-key": r"\bsk-[A-Za-z0-9_-]{20,}",
    "aws-key": r"\bAKIA[0-9A-Z]{16}\b",
    "slack-token": r"\bxox[baprs]-[A-Za-z0-9-]{10,}",
    "conn-string-password": r"[a-z]+://[^\s:/@]+:(?!<REDACTED>)[^\s@/]{3,}@",
    "private-abs-path": r"(/home/[a-z0-9_]+/|/share/nas\d+|/datas/store\d+|[A-Z]:\\\\Work|\\\\wsl)",
    "private-ip": r"\b(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b",
}
# 內部主機名清單本身不公開：從公開庫外的設定檔讀進來。
PRIVATE_RULES = os.path.expanduser("~/.config/bh/portfolio-private-rules.json")
PRIVATE = {}
if os.path.exists(PRIVATE_RULES):
    import json
    PRIVATE = json.load(open(PRIVATE_RULES, encoding="utf-8"))
    if PRIVATE.get("internal_host"):
        PATTERNS["internal-host"] = PRIVATE["internal_host"]
FORBIDDEN_NAMES = re.compile(r"(^\.env$|\.pem$|\.key$|_key$|^id_(rsa|ed25519)|\.sqlite3?$|^\.coverage$)")
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
ALLOW_FILE = "tools/sanitize_allow.txt"  # 每行「規則<TAB>相對路徑」，用於確認過的誤判


def main(root):
    if not PRIVATE:
        print("sanitize_check: 缺 ~/.config/bh/portfolio-private-rules.json，視為未通過")
        return 1
    allow = set()
    ap = os.path.join(root, ALLOW_FILE)
    if os.path.exists(ap):
        allow = {tuple(l.rstrip("\n").split("\t", 1)) for l in open(ap, encoding="utf-8") if "\t" in l}
    rx = {k: re.compile(v) for k, v in PATTERNS.items()}
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS]
        for f in files:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if rel in ("tools/sanitize_check.py", ".git"):  # git worktree 的 .git 是指標檔，不進 repo
                continue
            if FORBIDDEN_NAMES.search(f):
                hits.append(("forbidden-file", rel, 0))
                continue
            try:
                text = open(p, encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                for k, r in rx.items():
                    if r.search(line) and (k, rel) not in allow:
                        hits.append((k, rel, n))
    for k, rel, n in hits:
        print(f"{k}\t{rel}:{n}")  # 只印規則與位置，不印內容
    print(f"sanitize_check: {len(hits)} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
