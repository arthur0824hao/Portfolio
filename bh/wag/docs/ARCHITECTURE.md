# WAG 架構

WAG 負責「叫醒」：有工作在 Thread 裡等人接時，倒數後送出喚醒訊號，再觀察有沒有人真的接到。難的部分不是送訊號，而是不要重複送、不要送給不該醒的席位，以及分得清「送出了」和「接到了」。原始碼在 [../src/](../src/)。

## 組成

```mermaid
flowchart TD
    L["列出可處理的工作<br/>wag-list"] --> S["彙整現況<br/>wag-situation"]
    S --> C["判斷是否被擋<br/>wag-workset-block-classify"]
    C --> D["驅動迴圈<br/>wag-driver（唯一一個）"]
    D -->|"送喚醒"| T["席位"]
    T -->|"收工回條"| R["wag-close-log"]
    R --> H["WB 健康頁<br/>只讀回條"]
```

| 部分 | 檔案 | 職責 |
|---|---|---|
| 控制 | [wag-control.py](../src/wag-control.py) | 送什麼由主節點宣告；自動模式開不開由人決定。 |
| 驅動 | [wag-driver.py](../src/wag-driver.py) | 唯一的定時迴圈入口。 |
| 重啟 | [wag-standalone-restart.py](../src/wag-standalone-restart.py) | 只重啟那一個受監管的驅動，絕不另起一個沒人管的迴圈。 |
| 待辦清單 | [wag-list.py](../src/wag-list.py) | 列出每個席位可以動手的工作。 |
| 現況 | [wag-situation.py](../src/wag-situation.py) | 把各來源彙整成一個畫面，給驅動判斷。 |
| 被擋判斷 | [wag-workset-block-classify.py](../src/wag-workset-block-classify.py) | 判斷某席位手上的工作是不是全都在等別人；全在等就不叫醒它。 |
| 跨主機 | [wag-cross-host-aggregate.py](../src/wag-cross-host-aggregate.py) | 匯總其他主機上的席位狀態，帶世代編號，舊資料不會蓋掉新資料。 |
| 收工回條 | [wag-close-log.py](../src/wag-close-log.py) | 唯一可以寫收工回條的程式。 |
| 節奏契約 | [wag-wake-rhythm-contract.py](../src/wag-wake-rhythm-contract.py) | 檢查喚醒節奏的分工有沒有被改壞。 |
| 提示詞預算 | [wag-prompt-budget.py](../src/wag-prompt-budget.py) | 喚醒訊息有位元組上限，超過就擋。 |
| 複查抑制 | [wag-doctor-recheck-snapshot.py](../src/wag-doctor-recheck-snapshot.py) | 已經複查過、狀態沒變的項目不再重複提醒。 |
| 每日基準 | [wag-tier-baseline-daily.py](../src/wag-tier-baseline-daily.py) | 每天統計各優先層級的量，當作基準線。 |
| 健康頁 | [wag_health.py](../src/wag_health.py) | WB 上的 WAG 健康頁，只讀驅動與回條，不會觸發喚醒。 |

## 設計上的取捨

- **「送出」不等於「送達」**：驅動只記錄送出；送達要看收件端的收工回條。兩者分開記，才能發現「一直送、一直沒人接」的情況。
- **單一驅動**：同時有兩個迴圈在跑，就會重複叫醒、互相覆蓋狀態。所以重啟程式的規則是「重啟那一個」，不是「再開一個」。
- **檢查程式不能有副作用**：健康頁和各種檢查只讀，不會為了檢查而去叫醒誰。

喚醒的契約全文在 [Thread](../../thread/README.md) 那一區（WAG-WAKE）。

[回 WAG 說明](../README.md)
