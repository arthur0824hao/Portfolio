# Workbench 架構

Workbench（WB）是 BH 給人用的網頁。工作進度、檢查結果、待決事項和幾個操作按鈕都在這裡。這份文件說明後端怎麼分層、寫入怎麼把關，以及兩個實際做過的功能：清除按鈕與實驗組裝器（後者見 [EP](../../ep/docs/ARCHITECTURE.md)）。原始碼在 [../src/](../src/)。

標「未公開」的檔，這次沒有放進公開庫：多數是公開前的掃描規則命中（例如變數名稱長得像密碼），寧可先不放，設計仍寫在這裡。

## 分層

```mermaid
flowchart LR
    B["瀏覽器"] --> S["server.py<br/>登入、session、路由掛載"]
    S --> R["路由模組<br/>routes/*.py"]
    R --> P["讀取模型<br/>projection、provider"]
    P --> F["檔案、資料庫、各主機"]
    R -->|"寫入"| G["管理員＋CSRF＋寫入開關"]
    G --> F
```

- **server.py**（約 9,900 行）負責登入、session 和掛載路由。它含登入與 session 的實作，所以整檔不公開；這裡公開的是拆出來的模組。
- **拆分的接縫**：[app_factory.py](../src/app_factory.py) 是很小的依賴容器，[route_registry.py](../src/route_registry.py) 限定路由怎麼註冊。新功能一律寫成獨立的路由模組，用 `create_x_router(...)` 掛上去，不再往 server.py 裡加。
- **寫入把關**：會改資料的請求要同時通過三關：管理員登入、`x-csrf-token` 標頭、寫入開關。少一關就回 401／403，不執行。

## 讀取模型

頁面上的資料都經過唯讀的「投影」，請求路徑上不直接碰慢的來源：

| 模組 | 做什麼 |
|---|---|
| [resilient_provider.py](../src/resilient_provider.py) | 非阻塞的單飛快取。同一份資料同時有多個請求，只發一次查詢；來源慢的時候先回上一份好的結果，不讓頁面跟著卡。 |
| [seat_target_worktree_projection.py](../src/seat_target_worktree_projection.py) | Target 樹和 Work 樹必須從同一代資料讀出，避免畫面上兩棵樹對不起來。 |
| [obsidian_projection.py](../src/obsidian_projection.py) | 讀筆記庫，路徑必須落在允許的根目錄內。 |
| `note_artifact_projection.py`（未公開） | 一份筆記或產物要有對應證據才會被列為「已交」。 |
| [agent_state.py](../src/agent_state.py) | 代理閒置偵測、持續時間和倒數。 |

## 清除按鈕（2026-12-06）

需求：首頁一顆「清除」按鈕，按下去就永久刪掉所有節點上標成待刪（`_to_delete`）的資料夾。按鈕本身就是授權；做不到的節點，要把刪除動作打包交給人。

程式：[purge.py](../src/purge.py)（路由）、[purge-widget.js](../src/purge-widget.js)（按鈕）；每台節點上另有一支只用標準庫的代理程式負責盤點與刪除。

```mermaid
sequenceDiagram
    participant U as 人
    participant W as WB
    participant N as 各節點代理程式
    U->>W: 打開首頁
    W->>N: 盤點（背景，結果快取 5 分鐘）
    N-->>W: 每台的件數、大小、內容摘要
    U->>W: 按清除，再按一次確認
    W->>N: 執行，附上盤點時的摘要
    N->>N: 摘要不同就整台不刪
    N->>N: 每件：寫一行紀錄、讀回、才刪
    N-->>W: 實刪件數與回收空間
    W-->>U: 結果；失敗的節點打包成待審動作
```

設計上的幾個決定：

1. **按下的範圍等於看到的範圍**：執行時帶著盤點當下每台節點的內容摘要。若中間有人新增或移走檔案，摘要對不上，那台節點一件都不刪，請人重看。
2. **先留紀錄再刪**：每件刪除前，先在同一處的 History 紀錄檔追加一行（原路徑、雜湊、內容去處），寫入後讀回確認，才真的刪。紀錄寫不進去就不刪。
3. **標記保留**：資料夾內有 `PENDING` 或 `DO-NOT-DELETE` 標記檔就跳過。共用主機上只刪自己家目錄以內的東西。
4. **盤點不完整就不刪**：掃描超過時間預算時結果標為不完整，按鈕不給按。
5. **失敗不重試、交給人**：連不上或中途失敗的節點，產生一包可審的待執行動作和一張卡片，人放行後再執行，不自動重試。
6. **按鈕不擋頁面**：掛件非同步載入；沒登入（401／403）時自己移除，不影響頁面其他部分。

上線前實測：三台節點合計約 7,270 件、17 GB 待刪。第一次盤點時一台節點 2,257 件全部顯示「沒有內容去處」，追查是紀錄檔放在 History 資料夾裡面、而不是旁邊，代理程式找錯位置；改成往上找最近的 History 後才對。

## 其他路由

| 模組 | 用途 |
|---|---|
| [checkup.py](../src/checkup.py) | 健康檢查分頁 |
| [goals_board.py](../src/goals_board.py) | 目標看板的讀取模型 |
| [hang_watchdog.py](../src/hang_watchdog.py) | 卡住偵測，回報確切原因 |
| [bounded_probe_status.py](../src/bounded_probe_status.py) | 有上限的診斷探針狀態 |
| [skills.py](../src/skills.py) | 技能面板 |
| [themes.py](../src/themes.py) | 檔案即主題，丟進資料夾就能用 |
| [hook_store.py](../src/hook_store.py) | 鉤子開關，有上限的寫入 |
| [manual_transfer.py](../src/manual_transfer.py) | 人工轉交的回應正規化 |
| [kestrel_fleet.py](../src/kestrel_fleet.py) | 機群卡片 |

## 測試

每個拆出來的模組都有對應測試，例如 [test_resilient_provider.py](../src/test_resilient_provider.py)、[test_seat_target_worktree_projection.py](../src/test_seat_target_worktree_projection.py)、`test_note_artifact_projection.py`（未公開）、[test_obsidian_projection.py](../src/test_obsidian_projection.py)、[test_hook_store.py](../src/test_hook_store.py)、[test_manual_transfer.py](../src/test_manual_transfer.py)。只用標準庫的 `unittest`，可以離線跑。

[回 Workbench 說明](../README.md)
