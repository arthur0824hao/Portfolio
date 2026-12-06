# core｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [bh-action.py](./src/bh-action.py) | 289 | Run trusted local GitHub workflow run: steps; never claim hosted equivalence. |
| src | [bh-capabilities.py](./src/bh-capabilities.py) | 545 | bh.capabilities — a read-only, MEASURED manifest of which BH organs an external Advisor can |
| src | [bh-cns-cron-dispatcher.py](./src/bh-cns-cron-dispatcher.py) | 401 | BH-CNS Cron Dispatcher — reads registry/cron/state.yaml, dispatches due jobs.""" |
| src | [bh-cns-keepalive.sh](./src/bh-cns-keepalive.sh) | 146 | WORK_ROOT="${WORK_ROOT:-$HOME/Work}" |
| src | [bh-health-aggregate.py](./src/bh-health-aggregate.py) | 177 | Read the same three-tick driver heartbeat as the existing WB health API.""" |
| src | [boot-recover.sh](./src/boot-recover.sh) | 213 | boot-recover — one-command bring-up of the BH services that do NOT survive a machine reboot. |
| src | [bh-pg-lifecycle.sh](./src/bh-pg-lifecycle.sh) | 220 | bh-pg-lifecycle.sh — canonical PostgreSQL lifecycle nerve (start/stop/restart/status). |
| src | [bh-pg-backup.sh](./src/bh-pg-backup.sh) | 186 | export WORK_ROOT="${WORK_ROOT:-$HOME/Work}" |
| src | [bh-log-retention.sh](./src/bh-log-retention.sh) | 90 | ═══════════════════════════════════════════════════════════════════════════════ |
| src | [bh-agent-registry.py](./src/bh-agent-registry.py) | 157 | Seats the husk-indefinite-offline overlay retires at THIS source (seats: list). Their canonical |
| src | [bh_paths.py](./src/bh_paths.py) | 100 | Canonical BH path helpers. The .tkt -> .bh migration is COMPLETE — .bh is the sole |
| src | [bh-json.py](./src/bh-json.py) | 313 | bh-json.py — a discoverable, READ-ONLY JSON inspect/query nerve. No jq, no dependencies. |
| src | [bh-audit-jsonl.py](./src/bh-audit-jsonl.py) | 169 | Atomic, rotation-safe JSONL primitives for BH audit sinks. |
| docs | [core-scripts.operator-book.yaml](./docs/core-scripts.operator-book.yaml) | 456 | module: core-scripts |
| docs | [core-scripts.metabolism.yaml](./docs/core-scripts.metabolism.yaml) | 93 | core-scripts.metabolism.yaml — core-scripts body 代謝書（三件式神經書的第四本） |

這次沒有公開 3 個檔（只列檔名與原因，不列內容）：

- `src/metab.py`：掃描命中：secret-assign
- `docs/core-scripts.structure-book.md`：掃描命中：email
- `docs/core-scripts.wire-book.yaml`：掃描命中：email、private-abs-path
