# harness｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [harness-mirror.py](./src/harness-mirror.py) | 522 | Harness 外層＝當前最後一版 revision 的副本（Arthur 2026-11-21 13:36「你可以用這個保存歷史cold 而最後一版的就是現在的 ... 真正要讀的是外面的阿 你要同步到外面啊」、13:37「外面的要是當前最後一版revision的副本」、13:38「簡單來說就是照你建議」）。 |
| src | [harness-guard.py](./src/harness-guard.py) | 100 | Harness 三台一致的自動守門（Arthur 2026-11-21 23:31「同步啊那些的 該自動化就自動化 別浪費token」）。 |
| src | [harness-aligned.py](./src/harness-aligned.py) | 16 | 檢查書 harness-aligned：本機 Harness current.json revision 是否等於主節點的（相同 0、不同 1、讀不到主節點就不印→檢查書記 unparsable）。PO-Heron r1690""" |
| src | [primary-lease.py](./src/primary-lease.py) | 142 | 主節點租約（PO-Heron r1690；Arthur 12-06 05:06「那他開不了就不應該是主節點啊 BH節點網要自動處理啊」）。 |
| src | [claim-lint.py](./src/claim-lint.py) | 66 | claim-lint（PO-Heron r1692）：GLOBAL 裡宣告系統會自己做的事，檢查書要有 claim 指到它的 R131L 編號。 |
| src | [checkbook.py](./src/checkbook.py) | 181 | 檢查書 runner（PO-Heron r1687；Arthur 12-06 04:28「第一題就加個檢查書吧 登陸測試 並且也要進行代謝」）。 |
| src | [return-lint.py](./src/return-lint.py) | 1026 | Lint one reply (Markdown file) against the current Harness/RETURN-STRUCTURE.md before it is sent. |
| src | [registry-coverage.py](./src/registry-coverage.py) | 57 | registry-coverage — 物件註冊表覆蓋檢查（PO-Heron r1561）。 |
| src | [harness-project.py](./src/harness-project.py) | 460 | harness-project.py -- bh harness-project: render .bh/config/harness-book.yaml into per-platform |
| src | [test_harness_mirror_regress.py](./src/test_harness_mirror_regress.py) | 37 | 指標倒退防護測例（PO-Heron r1672，PR-PO-Heron-432）：看過的舊指標檔回流要蓋回；新 request_id 的回滾照做。""" |
| docs | [act-first.md](./docs/act-first.md) | 6 | IR｜先斬後奏 |
| docs | [arthur-card-format.md](./docs/arthur-card-format.md) | 13 | IR｜Arthur 卡片格式（WB inbox／Arthur 頁） |
| docs | [arthur-cli-yazi.md](./docs/arthur-cli-yazi.md) | 4 | IR｜給 Arthur 的終端機編輯步驟用 yazi |
| docs | [bounded-read.md](./docs/bounded-read.md) | 4 | IR｜讀取限定在已知路徑 |
| docs | [browser-helium.md](./docs/browser-helium.md) | 4 | IR｜瀏覽器一律用 Helium |
| docs | [circuit-id.md](./docs/circuit-id.md) | 9 | IR｜Circuit 多 ID；circuit 是 circuit:L2、議題是 circuit:L1 |
| docs | [collab-repo-pr-endpoint.md](./docs/collab-repo-pr-endpoint.md) | 10 | IR｜協作 repo 的 PR 終點 |
| docs | [design-figma.md](./docs/design-figma.md) | 16 | IR｜Figma 設計流程 |
| docs | [experiment-clean-start.md](./docs/experiment-clean-start.md) | 23 | IR｜實驗起點要乾淨 |
| docs | [fix-at-source.md](./docs/fix-at-source.md) | 14 | IR｜源頭修正（覆蓋式更新） |
| docs | [github-locator.md](./docs/github-locator.md) | 9 | IR｜GitHub 定位寫 <repo>:<branch> |
| docs | [husk-runtime-omp.md](./docs/husk-runtime-omp.md) | 10 | husk 執行環境（harness.husk） |
| docs | [module-ownership.md](./docs/module-ownership.md) | 17 | IR｜模組責任與前後端解耦 |
| docs | [naming-and-commit.md](./docs/naming-and-commit.md) | 13 | IR｜命名與 commit |
| docs | [one-worktree-per-id.md](./docs/one-worktree-per-id.md) | 4 | IR｜一個 ID 一個 worktree |
| docs | [rule-conflict-propose.md](./docs/rule-conflict-propose.md) | 4 | IR｜規則牴觸時主動提出修法 |
| docs | [scheduler-approval.md](./docs/scheduler-approval.md) | 6 | IR｜排程批准（含 return_nonempty） |
| docs | [shared-host-home-only.md](./docs/shared-host-home-only.md) | 4 | IR｜共用實驗機只在自己的 home 讀寫 |
| docs | [shell-zsh.md](./docs/shell-zsh.md) | 11 | IR｜shell script 一律 zsh |
| docs | [weave-zero-arthur-interaction.md](./docs/weave-zero-arthur-interaction.md) | 4 | IR｜Weave 內部零 Arthur 交互 |
| docs | [PROPOSED.md](./docs/PROPOSED.md) | 44 | proposed.*｜通用規格（任何 domain、任何席位） |
| docs | [RETIRED-SEATS.json](./docs/RETIRED-SEATS.json) | 13 | "schema": "bh/retired-seats/v1", |
| docs | [HARNESS.json](./docs/HARNESS.json) | 338 | "approval_id": "ARTHUR-ACP-LOOM-20260922-PO-HARNESS-GOVERNANCE-V1", |
| docs | [REVISION.json](./docs/REVISION.json) | 17 | "schema": "bh/harness-revision/v1", |

這次沒有公開 1 個檔（只列檔名與原因，不列內容）：

- `docs/DUAL-PO-AUTHORITY.json`：掃描命中：email
