# thread｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [thread-llm.py](./src/thread-llm.py) | 60 | Report active Cortex seats with recipient-readable Thread mail (R131L81).""" |
| src | [wake-log.py](./src/wake-log.py) | 225 | 醒來帳（PO-Heron r1670，PR-PO-Heron-429）。Arthur 2026-12-03 20:16「你說得出H跟G各自醒了幾次 再什麼時候嗎？」。 |
| src | [session-cap.py](./src/session-cap.py) | 180 | session-cap — Harness R131L146 第二層：session 檔超過上限，閒下來時同格換新 session。 |
| docs | [THREAD-ROUTING-CURRENT.json](./docs/THREAD-ROUTING-CURRENT.json) | 438 | "agent_reply": "Agent 直接寫入目標收件匣（bh/thread-llm/v2 zip）；各收件席自行讀取（direct_write.inbound）", |
| docs | [AGENT-HUMAN-TRANSFER.json](./docs/AGENT-HUMAN-TRANSFER.json) | 35 | "arrival": [ |
| docs | [WAG-WAKE.json](./docs/WAG-WAKE.json) | 53 | "schema": "bh/wag-wake-contract/v1", |
