# bh-engine｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [bh-engine.py](./src/bh-engine.py) | 1427 | bh engine — the per-host bh.cron executor (canon mem68432: all BH scheduling is bh.cron run by |
| src | [bh-engine-guardian.py](./src/bh-engine-guardian.py) | 693 | bh-engine guardian — the ONLY system-cron line on a host; its one job is keeping bh-engine alive |
| src | [bh-engine-sentinel.py](./src/bh-engine-sentinel.py) | 726 | bh-engine sentinel (WB M1): one resident per bh.machine, stdlib only. |
| src | [bh_engine_journal.py](./src/bh_engine_journal.py) | 132 | bh-engine log module: append-only JSONL journal shared by the Workbench router and every sentinel. |
| src | [bh_cron.py](./src/bh_cron.py) | 500 | bh.cron job format: loader, compiler and lint (canon mem68432, plan §3.2). |
| src | [cluster_primary.py](./src/cluster_primary.py) | 441 | M2 majority leases; PRIMARY.json is the only selected holder pointer. |
| src | [cluster-primary.py](./src/cluster-primary.py) | 85 | bh cluster-primary: inspect, authenticated passive voter, acquire or renew. |
| src | [connector-canary.py](./src/connector-canary.py) | 338 | One bh.cron connector probe; no resident loop, credential provisioning or cutover. |
| src | [bh_engine_tui.py](./src/bh_engine_tui.py) | 597 | Terminal dashboard for the existing bh-engine sensor and journal.""" |
| src | [dispatch.py](./src/dispatch.py) | 244 | bh.engine hot-plug dispatcher. |
| src | [bh_engine.py](./src/bh_engine.py) | 456 | bh-engine WB M1 router: sentinel/action bus over the bh_engine schema (Work-memory). |
| src | [host_routing.py](./src/host_routing.py) | 457 | Fixed-fleet SSH routing. Transport failures remain failures; requests never retry. |
| src | [remote_contract.py](./src/remote_contract.py) | 115 | class EffectClass(StrEnum): |
| src | [remote_policy.py](./src/remote_policy.py) | 259 | BH_FLOOR = { |
| src | [remote_engine.py](./src/remote_engine.py) | 349 | EffectClass, |
| src | [execution_surface.py](./src/execution_surface.py) | 164 | _MAX_TIMEOUT_SECONDS = 300 |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 54 | bh-engine 架構 |
| docs | [README.md](./docs/README.md) | 105 | bh.engine — sole husk install, hot-plug components |
| docs | [components.yaml](./docs/components.yaml) | 62 | bh.engine component registry — hot-plug SSoT |
