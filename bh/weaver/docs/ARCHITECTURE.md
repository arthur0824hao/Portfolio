# Weaver 架構

Weaver 接手已經定義好的工作包（Loom），照步驟執行，把產物讀回來對照驗收條件，最後把結果放回它該在的位置。它是 BH 裡「真的動手」的那一層，所以大部分設計都在回答同一個問題：動手之後，怎麼證明做了什麼、沒做什麼。原始碼在 [../src/](../src/)。

標「未公開」的檔，這次沒有放進公開庫：多數是公開前的掃描規則命中（例如變數名稱長得像密碼），寧可先不放，設計仍寫在這裡。

## 一件工作包的生命週期

```mermaid
flowchart TD
    A["送件<br/>submission"] --> B["准入<br/>admission"]
    B -->|"只有確定從未派出的才首次啟動"| C["執行<br/>jobs"]
    C --> D["讀回產物<br/>node_sensor"]
    D --> E["驗收<br/>progress：以回條為準"]
    E --> F["發布<br/>lifecycle_v3"]
    C -->|"被系統擋下"| G["待審動作<br/>blocked_looms"]
    G -->|"人放行"| C
```

| 階段 | 檔案 | 規矩 |
|---|---|---|
| 送件 | [submission.py](../src/submission.py) | 每次送件寫進帳本，之後的狀態都從帳本推得。 |
| 准入 | [admission.py](../src/admission.py) | 啟動與否由操作者的意圖決定；進行中件數只是參考。過去狀態不明的動作保留它的對帳身分，只有「排隊中、且有證據從未派出」的意圖可以第一次啟動。 |
| 執行 | [jobs.py](../src/jobs.py) | 停止、遠端中止、核對回傳、收尾，各自是明確的步驟。 |
| 讀回 | [node_sensor.py](../src/node_sensor.py) | 只從確切的執行目錄讀取宣告過的結果，有讀取上限。 |
| 驗收 | [progress.py](../src/progress.py) | 「通過」只從回條推得。經過多久與完成了多少是兩個分開的數字，不會因為跑很久就算完成。 |
| 發布 | [lifecycle_v3.py](../src/lifecycle_v3.py) | 已驗證的回傳，搬回原位置，再發布。每次搬動都要求目的地不可覆寫，並先讀回原本的內容留底。 |
| 關卡 | [check_approval.py](../src/check_approval.py) | 每一個檢查或關卡，都由一張人簽過的核准回條選定；沒有回條的關卡不會被套用。 |
| 待審動作 | `blocked_looms.py`（未公開） | 只處理人已確認放行的那一包，不會自己掃描、自己撿件。呼叫它的 WB 端負責確認操作者身分。 |
| 回條收件 | [return_ingest.py](../src/return_ingest.py) | 審回條、放進目標的收件匣；真正的執行交給人工轉交。 |
| 等待 | `bounded_await.py`（未公開） | 需要人回應的動作有明確的逾時與狀態，不會無限等。 |

## 索引與效能

`run_index.py`（未公開） 維護「所有執行過的工作」的索引，供 WB 畫面讀取。現在的做法是：

- 請求只複製記憶體裡的快照，不在請求路徑上掃檔。
- 背景工作者逐筆更新；某一筆讀得慢，就保留它上一版的結果，不拖累其他筆。
- 存檔的 JSON 是可重建的投影，不是資料庫。

這是修過的。早期版本每 900 秒重讀一次所有已結束的執行紀錄，件數一多，主機 CPU 長期被吃掉。查到原因後改成增量更新，已結束的紀錄不再重讀。

## 版本與回滾

Weaver 本身以不可變的版本目錄部署，每版用內容雜湊命名，`CURRENT.json` 指向目前版本並記下上一版。換版就是換指標；出問題時把指標改回上一版即可，不需要重新安裝。

## 跟其他部分的接點

- [weaver-standing-bind.py](../src/weaver-standing-bind.py)：排程端與 Weaver 的常駐綁定。
- [bh_engine_handover.py](../src/bh_engine_handover.py)：bh.cron 排程把工作交給 Weaver 的接口。
- 被擋下的動作打包格式見 [被擋的動作](../../blocked-action/README.md)；工作包格式見 [Loom](../../loom/README.md)。

[回 Weaver 說明](../README.md)
