# work-items｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [target_tree.py](./src/target_tree.py) | 449 | Target tree 自動分組（R131L129；Arthur 2026-11-21 21:06）。 |
| src | [seat.py](./src/seat.py) | 159 | 一鍵註冊／一鍵註銷席位（Arthur 2026-11-21 16:13「現在立刻把School-Goose-1 跟-2獨立創出來 -1是原School-Goose -2做一個副本 改名即可 |
| src | [seat-status.py](./src/seat-status.py) | 86 | Seat status table for a PO (ROOT-PO-Heron-7; Arthur 2026-12-01 16:49 drift: |
| src | [worktime-residual.py](./src/worktime-residual.py) | 100 | PO / Goose worktime completion gate, Arthur 2026-11-18 08:07. |
| docs | [DOMAIN-REGISTRY.json](./docs/DOMAIN-REGISTRY.json) | 101 | "schema": "bh/domain-registry/v0-draft", |
| docs | [CIRCUIT.json](./docs/CIRCUIT.json) | 92 | "schema": "bh/circuit/v1", |
| docs | [PORTAL-PARALLEL-LINES.json](./docs/PORTAL-PARALLEL-LINES.json) | 27 | "adoption": "selected Harness current＋owning Goose 讀回（Arthur G3＝A，2026-09-30）", |

這次沒有公開 1 個檔（只列檔名與原因，不列內容）：

- `src/worktime.py`：掃描命中：cloudflare-tunnel-id
