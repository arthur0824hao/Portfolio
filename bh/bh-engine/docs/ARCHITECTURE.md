# bh-engine 架構

bh-engine 是 BH 在每台主機上的執行層。排程、遠端動作、代理工具的進出口都經過它。這份文件說明它由哪些部分組成、各部分守什麼規矩，以及實際跑起來遇過的問題。原始碼在 [../src/](../src/)。

標「未公開」的檔，這次沒有放進公開庫：多數是公開前的掃描規則命中（例如變數名稱長得像密碼），寧可先不放，設計仍寫在這裡。

## 組成

```mermaid
flowchart TD
    CRON["系統排程只有一行：guardian"] --> ENG["bh-engine run<br/>每台主機一個常駐排程器"]
    REG["bh.cron 工作定義<br/>YAML，進版控"] -->|"整份編譯成功才換新"| ENG
    ENG --> JOBS["到期的工作"]
    WB["Workbench 動作佇列"] --> SEN["sentinel<br/>每台主機一個"]
    SEN -->|"只執行白名單動詞"| HOST["本機"]
    AGENT["代理（MCP 工具呼叫）"] --> ROUTE["host routing<br/>固定機群 SSH"]
    ROUTE --> HOST
    ENG --> J["journal：只記摘要，不記原文"]
    SEN --> J
```

| 部分 | 檔案 | 職責 |
|---|---|---|
| 排程器 | [bh-engine.py](../src/bh-engine.py) | 每台主機一個常駐行程，所有 BH 排程都是 bh.cron 工作，由它執行。它停了，排程就全停，所以另有 guardian 看著它。`--shadow` 只記下「本來要跑什麼」，不真的執行，用來試新排程。 |
| 守護 | [bh-engine-guardian.py](../src/bh-engine-guardian.py) | 系統 crontab 裡唯一的一行。用 `flock` 防重入、`timeout 50` 防卡死，複製到本機目錄執行，網路磁碟還沒掛上時也能跑。只負責讓排程器活著，失敗會退避重試。 |
| 工作格式 | [bh_cron.py](../src/bh_cron.py) | 工作定義是進版控的 YAML。未知欄位一律算編譯錯誤，打錯字不會悄悄改變行為。整份註冊表編譯不過，就繼續用上一份編譯成功的，不會只跑一部分。 |
| 遠端動作 | [bh-engine-sentinel.py](../src/bh-engine-sentinel.py) | 每台主機一個。循環是「回報心跳、領一件屬於本機的動作、執行、回報結果」。動詞是封閉集合（ping、host-facts、send-to-pane、script.execute 等），其他一律拒絕且不執行。傳輸只走 Workbench 的 HTTP API，主機不需要資料庫連線。 |
| 動作佇列 | [bh_engine.py](../src/bh_engine.py) | Workbench 端的路由，持有動作佇列的資料表。 |
| 日誌 | [bh_engine_journal.py](../src/bh_engine_journal.py) | 只追加的 JSONL，權限 0600。只記種類、參照、結束碼、時長、筆數和雜湊；原始參數、輸出和憑證不進日誌。日誌是稽核軌跡，不是逐字紀錄。 |
| 主節點 | [cluster_primary.py](../src/cluster_primary.py)、[cluster-primary.py](../src/cluster-primary.py) | 多數決租約。`PRIMARY.json` 是唯一的主節點指標；沒有心跳選舉、沒有搶占，選民的回覆用 SSH 驗證身分。 |
| 路由查詢 | `bh_engine_agent_route.py`（未公開） | 唯讀：查某個席位現在該由哪台主機處理。查不到就回拒絕，呼叫端不准退回舊名冊。 |
| 程式同步 | `node-source-sync.py`（未公開） | 更新各節點的 BH 指令與規則，不動機器上的工作資料。 |
| 連線探針 | [connector-canary.py](../src/connector-canary.py) | 一次性的 bh.cron 探針，檢查代理工具入口是否通。失敗留下證據並只通知一次；修好的事故會變成之後的回歸測試輸入。 |
| 代理鉤子 | [dispatch.py](../src/dispatch.py)、[README.md](./README.md) | 各家代理 CLI 只安裝這一個入口，鉤子元件每次事件時從註冊表讀，改 YAML 下一個事件就生效。預設來源壞了照原樣放行並留診斷；明確指定的來源壞了就失敗（exit 2），兩種情況都不會改用別的路徑。 |
| 終端儀表板 | [bh_engine_tui.py](../src/bh_engine_tui.py) | 讀既有的感測與日誌，畫成終端畫面，不另開資料來源。 |

## 代理工具的進出口

代理（例如 ChatGPT、Claude）透過 MCP 呼叫 BH 的工具。這一段的規矩寫在 [host_routing.py](../src/host_routing.py)、[remote_contract.py](../src/remote_contract.py)、[remote_policy.py](../src/remote_policy.py)、[remote_engine.py](../src/remote_engine.py)、[execution_surface.py](../src/execution_surface.py)：

1. **固定機群路由**：只能送到登記過的主機，經既有的 SSH 設定。工具參數不收憑證。
2. **傳輸失敗就是失敗**：不自動重試。回應保留原始的錯誤原因與「動作是否已開始」，另附修復建議和一張開給負責席位的回條。
3. **結果不明只能對帳**：動作狀態是 UNKNOWN 時，下一手只能先查它到底做了沒，不准直接再送一次。
4. **前景執行有上限**：單次最多 300 秒，逾時會終止整個行程群組。更長的工作走另一組「啟動、等待、讀輸出」的工具。

第 3 條是從實際狀況來的：網路層逾時時，呼叫端看不到遠端到底有沒有執行。只讀的查詢可以放心重試；會寫入的動作要先對帳，否則可能刪兩次、送兩次。

## 已知問題

- **入口有兩個副本，其中一個卡住時，約一半的呼叫會在 60 秒逾時。** 2026-12-06 實測：同一段時間內，簡單的 `echo` 一下成功一下逾時，與指令內容無關。目前的應對是唯讀呼叫重試、寫入呼叫先對帳；根本處理是讓入口偵測「卡住但沒斷線」的副本並把它摘掉，正在做。
- **排程器是單點**：guardian 保證它會被拉起來，但拉起來之前的那一分鐘內，排程是停的。

[回 bh-engine 說明](../README.md)
