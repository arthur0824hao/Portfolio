# panel｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [panel.py](./src/panel.py) | 1151 | Seat panel (Arthur 2026-11-18 08:34 method, 10:04 GO, 10:08 diffuse + cry channel). |
| src | [panel-board.py](./src/panel-board.py) | 132 | Render one seat's panel without replacing other seats' published heads. |
| src | [panel_alerts.py](./src/panel_alerts.py) | 88 | Panel 報警來源（PO-Heron r1660）。 |
| src | [panel_inbox.py](./src/panel_inbox.py) | 267 | Read-only inventory. Dispatch, artifact verification and adoption keep separate receipts.""" |
| src | [seat-panels.py](./src/seat-panels.py) | 275 | 每席的唯讀 panel（Arthur 2026-11-22 15:04「panel 分成編輯與 read，正常使用都是只讀，一切不需要 LLM 操作， |
| src | [cold-panel.py](./src/cold-panel.py) | 317 | Arthur 的 cold 總覽 panel（Arthur 2026-11-21 21:06「cold那邊你新增一個給我的panel」）。 |
| src | [install-panel-timer.sh](./src/install-panel-timer.sh) | 29 | PO-Heron 2026-11-22：每分鐘搬 hot 卡（hot-mover）＋重算 panel（cold-panel→seat-panels，5 分鐘內不重算）。 |
| src | [worktime-board.py](./src/worktime-board.py) | 83 | Cold page: every LLM seat's worktime flow (head/tail), projected from Harness/WORKTIME. |
| docs | [PO-REPORT.json](./docs/PO-REPORT.json) | 120 | "acp_report": { |

這次沒有公開 1 個檔（只列檔名與原因，不列內容）：

- `docs/PANEL.md`：掃描命中：cloudflare-tunnel-id、private-name
