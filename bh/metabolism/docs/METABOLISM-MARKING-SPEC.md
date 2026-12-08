# BH 代謝標記規格 v2（MARKING-SPEC）

> PO-Heron 2026-10-20 18:5x。依據：Arthur 18:46「讓Librarian第一次上工吧 把所有該代謝的都標記好 怎麼標記就讓你決定 執行標記讓Raven|Finch|subPO.G做」。

## 00. 代謝四步（Arthur 2026-10-20 19:35：「代謝總共是四個步驟喔 先聚合同類的，再拆分成模組，之後把切下來的部分distill 最後cleanse，如果有出入的話請以這個四步代謝為準」）

適用 GLOBAL/modules/代謝.md 的雙向追查規則。先追規則、觸發、寫入者，再追副本、實際讀者、決策與回寫，另找未標記的體內產生行為。標記只是候選，不能替代使用證據或授權。

### 12-08 歷史標記重審與行為實驗

12-08 前代謝帳的所有 mark 只作來源索引。舊 KEEP 不得排除重查，舊 DELETE 不授權刪除。現行保護、保密、保全與人工核准仍有效。從現行產生者與使用者獨立建候選集，再與歷史帳交叉核對，保留原始標記與本次判定的區別。

BH 自身也是研究。每次變更或保留決定都要能檢驗。沿用同一份工作紀錄，事先說明要改善什麼、預期和最小對照，事後記錄觀測、代價、反例、受影響使用方及回退條件。能由既有資料重算就不另生逐件回條。已知結果標為回溯，未觀測保持未知。不得為驗證而重新接觸隔離資源。

v2 起本規格以四步為骨架；v1 與四步有出入處一律以四步為準。

| 步 | 做什麼 | 帳本欄位 | 誰 |
|---|---|---|---|
| 1 聚合 | 同類的放在一起（同主題、同產出源、同類型的檔或內容） | `group` | 執行者掃描時先填建議 group，Librarian 定案 |
| 2 拆模組 | 每個 group 決定歸屬的現行模組（哪個唯一來源、哪個 owner 擁有）；不屬任何模組的就是「切下來的部分」 | `module`（`-`＝切下來的） | Librarian 定，owner 確認 |
| 3 distill | 切下來的部分裡還有用的內容，蒸餾進對應模組的現行來源，回寫 evidence | `evidence` | 該模組 owner |
| 4 delete | 蒸餾完、內容已有去處的原件搬進Work 根的 `_to_delete/`；永久刪除＝Arthur 按 WB 首頁「清除」（fallback：hot 刪除卡＋blocked loom）；MOVE／REBUILD／COMPACT 歸第 3 步 distill（GLOBAL〈代謝＝四步〉） | `mark`、`status` | 執行者搬；Arthur 清除 |

順序不能跳：沒有 group 不定 module；module 為 `-` 且還沒 evidence 的不能 cleanse（REBUILD 類例外：可重建，不需蒸餾）。

## 0. 原則

- **標記不動檔。** 這一輪只產生標記，不搬、不刪、不改原檔；標記本身就是決策紀錄，可整批撤回。唯一例外見 §5（D 槽緊急）。
- **標記放在旁邊的帳本，不寫進原檔、不改檔名。** 原檔的 SHA 不變，指標和連結不會壞。
- **分工**：掃描與寫帳本＝執行者（Raven／Finch／PO-Goose，機器活）；DELETE＝搬進Work 根的 `_to_delete/`，前提＝該部位 History JSONL 已有該件內容去處（distill 去處，或與保留件同 sha256）；沒有內容去處的不搬，退回 Librarian-Goose 補 distill；`_to_delete/` 由 Arthur 按 WB 首頁「清除」永久刪除，按鈕不能用時席位在 hot 開刪除卡並打包 blocked loom（GLOBAL〈代謝＝四步〉）。 分類規則、模糊項判定、總帳，以及執行者沒做或做不完時的直接執行＝Librarian-Goose（最終 sink，BH-266）；可回退的先斬後奏（BH-267），不等抽樣核准。執行者照 §3 規則能自己判的直接標；判不了的標 `ASK`，交 Librarian。
- 各席自己的 C24 代謝照舊；本帳本把各席回報也收進來，Librarian 核對數字。

## 1. 帳本位置與格式

- 位置：`<WORK_ROOT>\Obsidian\BH\Metabolism\LEDGER\<executor>\<scope>.jsonl`（一個 scope 一檔，例 `Raven/wsl-home.jsonl`、`Finch/git-worktrees.jsonl`、`subPO-Goose/node-a-thread.jsonl`）。
- 每行一筆（一個檔或一個目錄單位，目錄可當一筆以免爆量；目錄筆要附件數與總 bytes）：

```json
{"id": "<executor>:<scope>:<seq>", "path": "<絕對路徑>", "kind": "file|dir",
 "step": "AGGREGATE|MODULE|DISTILL|CLEANSE", "group": "<同類鍵，例 raven-loom-source-cache>", "module": "<歸屬模組或 ->",
 "bytes": 0, "files": 1, "sha256": "<檔案才填>", "mtime": "<ISO>",
 "owner": "<席位或 Arthur 或 UNKNOWN>", "mark": "<§2 標記>", "reason": "<一句話>",
 "evidence": "<內容已在哪個現行來源；KEEP/DISTILL 必填>",
 "rebuild": "<可重建時怎麼重建，例 conda env create -f …>",
 "marked_by": "<executor>", "marked_at": "<ISO>", "rule": "<§3 規則編號>",
 "status": "MARKED|ASK|CONFIRMED|EXECUTED|REVERTED"}
```

- 每個 scope 另寫一份 `<scope>.summary.json`：各 group 與各標記的筆數與 bytes 合計、掃描起訖時間、掃描範圍、略過範圍與原因。

## 2. 標記（mark；第 4 步 cleanse 的處置，加上 KEEP／DISTILL／ASK）

| mark | 意思 | 之後誰做什麼 |
|---|---|---|
| `KEEP` | 現行來源、進行中、被指標引用、憑證、Arthur 原件 | 不動 |
| `DISTILL` | 有用內容還沒進現行來源 | owner 先蒸餾，回寫 evidence 後改標 MOVE |
| `MOVE` | 已蒸餾或已無用，可移進Work 根的 `_to_delete/`（可還原） | 執行者照 §4 執行 |
| `REBUILD` | 可重建的快取或產物（套件快取、建置產物、可重下載的模型） | 執行者可直接清（§5） |
| `DELETE` | 內容已有去處，搬進Work 根的 `_to_delete/` 等 Arthur 按 WB「清除」 | 執行者搬；Arthur 清除 |
| `COMPACT` | 不是刪檔，是回收空間（vhdx 壓縮、git gc、DB vacuum） | 需停服務者屬 Arthur gate |
| `ASK` | 規則判不了、owner 不明、或可能是別人的進行中資料 | Librarian 直接判定並執行（可回退：preimage 進 _to_delete/、事後通知 owner）；只有不可回退的才問 Arthur |

## 3. 判定規則（執行者可直接套用）

- R1 **KEEP 一律優先**：憑證與金鑰、`Harness/revisions` 中被 current／ACTIVE／POINTER／history 指到的版本、各席 `Plan/CURRENT*`、收件匣根目錄未讀件、Arthur 原件（`Thread/Arthur/**`、Arthur 上傳原檔）、進行中 PR 的分支與 worktree、Obsidian `Main/**` 筆記本身。
- R2 **REBUILD**：conda `pkgs` 快取、pip／npm／uv／huggingface／torch 的 cache、`__pycache__`、`node_modules`（有 lockfile 可重裝者）、建置輸出（dist、build、`.next`、`media/videos/*/partial_movie_files`）。模型權重只有在能從公開來源重下載、且 rebuild 欄寫得出指令時才標 REBUILD，否則 ASK。
- R3 **MOVE（已合入）**：git 分支已合入 base 且無開著的 PR → 分支與其 worktree 標 MOVE（worktree 先確認沒有未提交變更，有就 ASK）。
- R4 **MOVE（過期 TEMP）**：`TEMP/<席位>/` 下 30 天未改、且不在該席 Plan／收件匣引用中的項目；可回復移存統一用 Work 根的 `_to_delete/`。
- R5 **MOVE（Thread History 超量）**：各席 History 超過 Harness 保留範圍（現行 200 件／Plan 10 版）的最舊件。
- R6 **DISTILL**：TEMP 或 History 裡的報告、回件、證據，若內容被現行來源引用不到（evidence 找不到落點）→ DISTILL，owner＝產出席。
- R7 **COMPACT**：`ext4.vhdx`、`.git`（`git count-objects -vH` 的 garbage 與 pack 可回收）、PG／SQLite 檔。
- R8 **ASK**：owner 判不出、跨席共用目錄、資料集與實驗產物（`results`、`runs`、`checkpoints`）、任何 > 5 GB 但規則沒命中的單位。

## 4. 執行（標記被確認之後）

- MOVE：Work 根的 `_to_delete/` 保留相對路徑與 SHA；一輪多步打成一個 loom（C22）；帳本 status 改 EXECUTED 並記 loom id。
- DELETE：只表示依 §00 移存。無人反對不等於授權永久刪除，實刪與回執依 GLOBAL R131L99、194。
- REVERT：任何人發現標錯，帳本該筆改 REVERTED 並寫原因；已 MOVE 的搬回原位。

## 5. D 槽緊急例外（2026-10-20：D:\ 剩約 1%）

- Raven 可先直接清 R2 `REBUILD` 中的套件快取類（`conda clean -a`、`pip cache purge`、各 cache 目錄），清前清後記 free bytes，帳本照樣記 EXECUTED。
- 其他類別照 §0 先標後做。vhdx 壓縮（COMPACT）要停 WSL，屬 Arthur gate，由 Raven 備好步驟與預期回收量。

## 6. 範圍分派（第一次上工）

| 執行者 | scope | 優先 |
|---|---|---|
| Raven | `wsl-home`：/home/node-a 中 ~/Work 以外（約 650 GB，R677 du 清單）；`wsl-work-temp`：~/Work/TEMP、~/Work/.bh；`d-bh`：<WORK_ROOT>\Obsidian\BH\TEMP 與各席 Thread History；`vhdx`：壓縮預估 | 1（容量） |
| Finch | `git-worktrees`：~/Work/worktrees（31 GB）與 BH/TEMP 下的 worktree；`git-branches`：BH.Github／bh-weaver 已合入分支；`git-objects`：~/Work/.git gc 預估；`wb-data` | 2 |
| PO-Goose | `node-a-thread`：Thread/Goose/** 各席 Plan／History；`bh-engine-state`：bh-engine journal、state、log 與 resident runs；`adapters`：GitHub 測試資料 | 3 |
| Librarian-Goose | 讀全部帳本：判 ASK 並直接處置、抽樣複核（不擋執行）、核各席 C24／r672 回報數字、出總帳 | 收齊後 |

## 6b. v1 → v2 對應

已照 v1 寫的帳本不用重寫：補 `group` 欄即可（Librarian 可代補）；`module`、`step` 由 Librarian 在第 1、2 步定案時補上。

## 7. 總帳（Librarian 交雙 PO 與 Arthur）

每個 scope 一行：group 數、各 group 歸屬模組、標記筆數與 bytes（依 mark 分）、已執行、ASK 待決、抽樣錯誤率；最上面一行寫「可立即回收空間」與「需要 Arthur 決定的事」。
