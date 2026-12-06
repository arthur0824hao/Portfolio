# BH（Become Human）

> 這裡是展示用的節錄：挑出來的原始碼與設計文檔，已去識別化，不能直接安裝。可以自己架節點的 starter kit 正在製作中。
> This is a curated, sanitized excerpt for reading, not an installable release. A starter kit for running your own node is in progress.

BH 是我（郝東彥）一個人設計、維運的多代理工作系統。它讓 ChatGPT、Claude 這類 AI 代理分散在三台主機上，接手彼此的工作；碰到刪檔、重啟服務、對外發布這類動作，會停下來交給我決定。

BH is a multi-agent system I designed and run by myself. It lets AI agents on three machines pick up each other's work, and makes them stop and hand risky actions (deleting files, restarting services, publishing) to a human.

想先看做事的方法：[方法論](./methodology/README.md)。想看最新數字：[現況](./live/STATS.md)（每天自動更新）。

## 要解決的問題

我用 AI 代理做研究和開發時，遇到三個問題：

1. **對話一換就失憶**：前一個代理做過什麼、結果放在哪，下一個不知道，只能重做。
2. **規則會漂移**：規則寫在提示詞裡，代理會慢慢不照做，同一個錯一犯再犯。
3. **沒人把關**：代理能直接在主機上下指令，刪檔、重啟服務沒有人先看過。

## 我怎麼做

| 問題 | 做法 | 子系統 |
|---|---|---|
| 對話一換就失憶 | 每件工作都有交接信，帶識別碼與內容雜湊，下一手可以追回原件；長期職責分給 28 個「席位」，各有收件匣 | [Thread](./thread/README.md)、[工作項追蹤](./work-items/README.md) |
| 規則會漂移 | 規則分全域、類型、集群、個別席位四層，每版都有版本號；排程定期檢查三台主機的規則版本是否一致，落後就自動補上 | [Harness](./harness/README.md) |
| 沒人把關 | 代理被系統擋下的動作不准重試或繞路，要打包交給我審；我放行才執行，每次放行都留收據 | [被擋的動作](./blocked-action/README.md)、[Loom](./loom/README.md)、[Weaver](./weaver/README.md) |

同一個錯出現第二次，就升成規則或自動檢查。例如卡片格式、回覆版型都寫了 lint 自動檢查。

```mermaid
flowchart TD
    A["我設定目標與規則"] --> B["代理接手，讀交接信和當版規則"]
    B --> C["代理寫工作包，附驗收條件"]
    C --> D["執行器照包執行"]
    D --> E["代理讀回產物，核對驗收條件"]
    D -->|"動作被系統擋下"| F["不重試，打包交給我"]
    F -->|"我放行"| D
    B -->|"需要人判斷"| G["我在卡片上決定"]
    G --> C
```

## 實例：一次被擋下的刪除

2026-11-26，一個席位照規則要刪掉用完的工作目錄，系統回「拒絕不符權限的操作」。它沒有換方法硬刪，而是把動作、原始錯誤訊息、會動到哪裡打成一包交給我。我看過後沒有放行。完整紀錄和可執行的示範在 [blocked-action/](./blocked-action/README.md)。

11/17 到 12/06 之間，我放行了 35 包、不放行 2 包，每一包都查得到原始訊息和收據。

## 實例：三台主機的規則自動對齊

規則檢查從 11/21 開始定期執行，到 12/06 共記錄 457 次，其中 33 次發現另一台主機的規則落後，自動把新版推過去再驗一次。最新數字見 [live/STATS.md](./live/STATS.md)，每天自動更新。紀錄節錄（主機名已改寫）：

```json
{"at": "2026-12-03T21:18:25+0800", "rev": "cfddf59dbfdf",
 "peers": {"node-b": {"before": "1fe64cd9b96f", "pushed": true, "after": "cfddf59dbfdf", "after_ok": true}}}
```

## 這個資料夾放了什麼

BH 本體在私人庫，裡面有主機設定和憑證，所以不公開。這裡放的是：

- [方法論](./methodology/README.md)：錯誤怎麼記、規則怎麼改、什麼時候問人
- [現況](./live/STATS.md)：每天從私人庫自動算出的數字，以及節錄的規則與技能原文
- 每個子系統的說明（下方索引）
- 真實紀錄的節錄，路徑與主機名已改寫
- 6 支重寫過的示範程式，只用 Python 標準庫，可以離線執行，例如 `python bh/blocked-action/demo.py`

## 名詞表

| 名詞 | 在 BH 裡的作用 |
|---|---|
| 席位 | 可交接的長期職責，各有負責事項與收件匣。 |
| Harness | 選定一版規則，依全域、席位類型、集群及個別席位套用。 |
| Thread | 帶有識別碼與內容雜湊的交接信，回覆可追溯到原件。 |
| panel | 每輪開工時列待辦、收工時對照產物與回條的檢查面板。 |

## 從問題找到子系統

| 你想知道什麼？ | 子系統 |
|---|---|
| 如何沿著交接信找回原文和收存回條？ | [Thread](./thread/README.md) |
| 下一手如何知道一件工作由誰負責、卡在哪裡？ | [工作項追蹤](./work-items/README.md) |
| 不同角色接手時，依據的是哪一版規則？ | [Harness](./harness/README.md) |
| 工作開始前，要把哪些驗收條件寫進工作包？ | [Loom](./loom/README.md) |
| 工作包交出去後，怎麼知道哪些步驟做完了？ | [Weaver](./weaver/README.md) |
| 實驗結束後，如何把結果對回原紀錄？ | [EP（ExperimentPipeline）](./ep/README.md) |
| 送出喚起訊號後，怎麼判斷有沒有人接到？ | [WAG](./wag/README.md) |
| 各個代理學到的教訓、決定和使用者原話存在哪裡，下一手怎麼查到？ | [bh-mem（共用記憶）](./bh-mem/README.md) |
| 系統有哪些工具，如何查它們彼此的關係？ | [Nerve](./nerve/README.md) |
| 排程、開機復原和健康檢查由誰執行？ | [core（基礎腳本）](./core/README.md) |
| 代理每一步前後被檢查什麼？ | [hooks（檢查點）](./hooks/README.md) |
| 有哪些排程與元件，怎麼知道它們還正常？ | [bh-cns（登記表）](./bh-cns/README.md) |
| 人在主機外怎麼打開 Workbench？ | [web-gateway（外部入口）](./web-gateway/README.md) |
| 工具請求從哪裡進入執行環境？ | [bh-engine](./bh-engine/README.md) |
| 人從哪裡看工作進度、回覆待決事項？ | [Workbench](./workbench/README.md) |
| 怎麼看出有哪些證據還沒補齊？ | [Panel](./panel/README.md) |
| 需要人的決定時，下一手如何看見並接續？ | [看板與卡片](./board-cards/README.md) |
| 整理舊資料後，如何確認原件仍可查？ | [代謝](./metabolism/README.md) |
| 代理被系統擋下時，怎麼交給人決定？ | [被擋的動作](./blocked-action/README.md) |
