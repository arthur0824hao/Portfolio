# 被擋的動作｜代理碰到權限拒絕時怎麼辦？

代理在主機上下指令時，系統或平台可能拒絕某個動作，例如刪檔被拒、重啟服務需要權限、平台審核擋下。BH 的規則是：

1. **不重試，也不繞路**：不准換工具、換寫法、用編碼把內容藏起來再送一次。
2. **打包交給人**：把動作、被擋的原始訊息、會動到哪裡打成一包，放進只有人能放行的資料夾，再開一張卡通知 Arthur。
3. **人放行才執行**：Arthur 看過後，自己把包移到執行佇列，系統留一筆放行收據；不放行就移到 `declined/`。

```mermaid
flowchart LR
  A["代理執行動作"] -->|"被拒絕"| B["不重試，打包"]
  B --> C["blocked/ 資料夾＋通知卡"]
  C -->|"Arthur 放行"| D["移到執行佇列，留收據"]
  C -->|"Arthur 不放行"| E["移到 declined/"]
  D --> F["執行器照包執行，結果回原席位"]
```

## 一筆真實紀錄

2026-11-26，負責開發環境的席位照規則收掉一個用完的工作目錄。`git` 已把它從清單移除，但刪目錄時被系統拒絕。席位沒有重試，打包交給人，包裡的 `BLOCKED.json`（路徑已改寫）：

```json
{
  "schema": "bh/blocked-loom/v1",
  "seat": "Portal-Heron",
  "round": "r1467",
  "at": "2026-11-26T19:55+08:00",
  "action": "收掉已不用的舊 worktree ~/worktrees/socrates-migration-determinism（無未提交改動）",
  "tool": "bh.exec：git worktree remove ~/worktrees/socrates-migration-determinism",
  "block_message_raw": "error: 刪除 '~/worktrees/socrates-migration-determinism' 失敗: 拒絕不符權限的操作",
  "state_after": "git 已把這個 worktree 從清單移除；目錄還在，剩 14 項刪到一半的檔案，沒有未提交的改動",
  "harness": "GLOBAL「git 一律推、worktree 用完就收」",
  "not_retried": true
}
```

這一包最後沒有放行，移到了 `declined/`。

## 實際用量

2026-11-17 到 12-06：

- Arthur 放行 35 包，每包都有收據。最近一包是 12-06 凌晨重啟一台主機上的轉送服務。
- 不放行 2 包。

## 自己跑跑看

```
python demo.py
```

示範重現上面的流程：動作被拒、打包、人審、放行或不放行。全程只用暫存資料夾。

[回 BH 首頁](../README.md) · [Loom](../loom/README.md) · [Weaver](../weaver/README.md)

---

這一區實際的原始碼與設計文檔（自動同步、已去識別化）：[FILES.md](./FILES.md)
