# EP 架構

EP（ExperimentPipeline）把模型訓練與評估排成實驗，記下條件、狀態與結果。這份文件講 BH 這一側的工具：怎麼找到實驗、怎麼判斷它真的在跑、怎麼把報告裡的數字對回原實驗，以及 2026-12-06 做的實驗組裝器。原始碼在 [../src/](../src/)。

標「未公開」的檔，這次沒有放進公開庫：多數是公開前的掃描規則命中（例如變數名稱長得像密碼），寧可先不放，設計仍寫在這裡。

## 組成

```mermaid
flowchart TD
    ASM["實驗組裝器（WB）<br/>選元件、看資料閘門"] -->|"只產生草稿"| DRAFT["實驗草稿包"]
    DRAFT -->|"人審過才建立"| EXP["實驗"]
    EXP --> RUN["訓練與評估<br/>（GPU 節點或租用機）"]
    RUN --> DB["EP 資料庫"]
    SENSE["存活、GPU、進度感測"] --> RUN
    DB --> CITE["報告引用解析"]
    DB --> ARCH["中央封存"]
```

## 找得到、查得到

| 工具 | 回答的問題 |
|---|---|
| [ep-where.py](../src/ep-where.py) | 這台機器該讀哪個 EP 資料庫、現在的執行環境在哪？ |
| [launcher.py](../src/launcher.py) | 各節點的 `ep` 指令都綁到同一個被認可的資料庫，不各自開一份。 |
| [ep-explain.py](../src/ep-explain.py) | 這個結論是哪幾場實驗支持的？這場實驗現在能不能跑、為什麼？ |
| [ep-cite-resolve.py](../src/ep-cite-resolve.py) | 報告裡引用的數字，對應到哪一場實驗的哪一個結果？ |
| [ep-central-archive.py](../src/ep-central-archive.py) | 一條實驗譜系結束後，整條封存，再從乾淨的起點重來。 |
| [ep_analytics.py](../src/ep_analytics.py) | WB 上的實驗統計。 |

## 判斷「真的在跑」

實驗最常見的壞狀況不是報錯，而是看起來在跑、其實早就停了。這幾支各自只看一件事：

| 工具 | 看什麼 |
|---|---|
| [ep-worker-liveness-sensor.py](../src/ep-worker-liveness-sensor.py) | 執行端的行程還在不在；唯讀，訊號另外送。 |
| [ep-gpu-health.py](../src/ep-gpu-health.py) | 用到 GPU 的當下檢查有沒有硬體錯誤。 |
| [ep-progress-freshness-lint.py](../src/ep-progress-freshness-lint.py) | 進度多久沒更新；抓「行程還在但沒進度」的殭屍實驗。 |
| [ep-required-cohort-truth.py](../src/ep-required-cohort-truth.py) | 一組必須一起完成的實驗，是否全部真的完成；缺一個就判不通過。 |
| [ep-paper-run-preflight.py](../src/ep-paper-run-preflight.py) | 正式跑論文數字前，把過去踩過的三個坑先檢查一遍。 |

另有兩支 lint 防止規則退化：[ep-pod-pin-discipline-lint.py](../src/ep-pod-pin-discipline-lint.py) 檢查租用機的固定規則有沒有被違反，[ep-owner-supersession-lint.py](../src/ep-owner-supersession-lint.py) 擋住已廢止的權限關卡被寫回文件。`ep_cold_sync.py`（未公開） 負責實驗資料在節點間的冷備份。

## 實驗組裝器（2026-12-06）

需求：研究者想用拼裝的方式組一場新實驗，而不是複製舊設定檔再改。畫面分成四區，依序是資料集、前處理、模型、後處理；模型區左邊是並行的處理路線，右邊是投影層、語言模型、LoRA、注入方式和訓練目標。

程式：[exp_assembler.py](../src/exp_assembler.py)。

規則：

1. **元件有插槽，插錯會被擋**：每個元件宣告自己需要哪些插槽。例如某個特徵抽取元件需要前處理區先有對應的抽取步驟，缺了就不能送出；跨區的綁定不合法也一樣擋下。
2. **訓練過的權重記得它的來源**：已訓練的 LoRA 會記下它是在哪一組資料切法和篩選條件下訓練的。換了資料卻沿用這份權重，會被標成不相容。
3. **資料閘門用真實數字**：選定資料切法後，後端實際執行資料打包的檢查程式，把每一組通過與不通過的筆數回給畫面（例如「dev 4 人 12／16」）。結果依輸入檔大小、修改時間和參數快取，送出時再跑一次，不信任畫面上的舊數字。
4. **只產生草稿**：送出的結果是一個狀態為「不可直接啟動」的草稿包，寫在觀察區，不寫進正式的實驗目錄。要真的開跑，由人審過再建立。
5. **前後端用同一份規則**：後端的檢查與頁面上的檢查一一對應，有 17 個測試確認兩邊判斷一致。

為什麼不讓組裝器直接開跑：一場實驗動輒十幾小時 GPU，錯一個插槽就白跑。讓機器擋掉明顯的錯，剩下的交給人看一眼，比事後追查便宜。

[回 EP 說明](../README.md)
