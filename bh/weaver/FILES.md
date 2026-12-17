# weaver｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [submission.py](./src/submission.py) | 297 | Build attribution input. This does not grant launch authority. |
| src | [admission.py](./src/admission.py) | 102 | Operator intents control launch; WIP is an advisory projection. |
| src | [jobs.py](./src/jobs.py) | 426 | Resolve exact native run roots; signal only the bridge's registered process groups.""" |
| src | [node_sensor.py](./src/node_sensor.py) | 79 | Bounded read-only capture of declared native node results from exact run roots.""" |
| src | [progress.py](./src/progress.py) | 187 | Acceptance is receipt-derived. Elapsed time and terminal coverage are separate.""" |
| src | [lifecycle_v3.py](./src/lifecycle_v3.py) | 353 | Verified return -> exact origin custody -> terminal publication. |
| src | [check_approval.py](./src/check_approval.py) | 21 | Runtime registry: every check/gate is selected by an Arthur approval receipt.""" |
| src | [return_ingest.py](./src/return_ingest.py) | 95 | PO-owned receipt review and target-scoped inbox staging; actor execution is human transfer.""" |
| src | [weaver-standing-bind.py](./src/weaver-standing-bind.py) | 281 | Raven side of the Weaver standing binding (contract .bh/contracts/weaver-standing-binding-v1.json). |
| src | [bh_engine_handover.py](./src/bh_engine_handover.py) | 336 | bh.cron -> Weaver standing handover (Arthur G23b=A, 2026-10-01; contract .bh/contracts/bh-job-table-v1.json). |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 54 | Weaver 架構 |
