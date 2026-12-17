# wag｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [wag-control.py](./src/wag-control.py) | 296 | Canonical Thread WAG control. Prime declares payload; Arthur controls auto. |
| src | [wag-driver.py](./src/wag-driver.py) | 97 | Implementation of the existing sole wag-standalone-tick-loop entrypoint.""" |
| src | [wag-standalone-restart.py](./src/wag-standalone-restart.py) | 196 | Restart the single supervised WAG driver; never launch an orphan loop.""" |
| src | [wag-list.py](./src/wag-list.py) | 296 | wag-list.py — BH.WAG.list actionable-work module (Arthur 2026-06-22 mem28545). |
| src | [wag-situation.py](./src/wag-situation.py) | 158 | wag-situation.py — aggregate situational surface for the WAG pulse (Arthur 2026-06-24「WAG 沒在正確時間 |
| src | [wag-workset-block-classify.py](./src/wag-workset-block-classify.py) | 615 | wag-workset-block-classify.py — classify whether an agent's directed WPT workset is |
| src | [wag-cross-host-aggregate.py](./src/wag-cross-host-aggregate.py) | 244 | bh wag-cross-host-aggregate — generation-bound remote-edge aggregation for WAG seat truth |
| src | [wag-close-log.py](./src/wag-close-log.py) | 127 | wag-close-log — canonical writer for the WAG heartbeat close receipt (Aster route mem34125: |
| src | [wag-wake-rhythm-contract.py](./src/wag-wake-rhythm-contract.py) | 102 | Validate the BH/WAG wake rhythm split.""" |
| src | [wag-prompt-budget.py](./src/wag-prompt-budget.py) | 79 | wag-prompt-budget — byte-budget gate for .bh/prompts/wag (Woodpecker-18 Q2=A, Arthur A). |
| src | [wag-doctor-recheck-snapshot.py](./src/wag-doctor-recheck-snapshot.py) | 178 | wag-doctor-recheck-snapshot.py — WAG doctor/external-review recheck suppression comparator. |
| src | [wag-tier-baseline-daily.py](./src/wag-tier-baseline-daily.py) | 143 | wag-tier-baseline-daily.py — daily WAG priority-tier baseline summary. |
| src | [wag_health.py](./src/wag_health.py) | 78 | Read existing driver and completed-tick receipts; never tick or deliver a wake.""" |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 42 | WAG 架構 |
