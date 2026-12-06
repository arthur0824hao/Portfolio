# ep｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [ep-where.py](./src/ep-where.py) | 126 | bh ep-where — point-of-use EP DB / current-runtime pointer (P-Aster-24 Q1=A, mem34177). |
| src | [ep-explain.py](./src/ep-explain.py) | 192 | ep-explain — EP claim/runnable EXPLAIN SURFACE (Arthur P-aster-402 Q1=A; Lark 2026-07-08). |
| src | [ep-cite-resolve.py](./src/ep-cite-resolve.py) | 98 | ep-cite-resolve — EP report-cite resolver (Lark 2026-07-08, Woodpecker W-25 Q1=A). |
| src | [ep-central-archive.py](./src/ep-central-archive.py) | 452 | ep-central-archive — EP lineage central-archive + fresh-start motor. |
| src | [ep-worker-liveness-sensor.py](./src/ep-worker-liveness-sensor.py) | 169 | Canonical EP worker liveness sensor (read-only runtime join + gated signal emit).""" |
| src | [ep-gpu-health.py](./src/ep-gpu-health.py) | 85 | bh ep-gpu-health — point-of-use GPU fault detector for the local EP worker (Lark 2026-07-08). |
| src | [ep-progress-freshness-lint.py](./src/ep-progress-freshness-lint.py) | 181 | ep-progress-freshness-lint — BH-side observability guard for the W-27 informed-zombie class. |
| src | [ep-required-cohort-truth.py](./src/ep-required-cohort-truth.py) | 149 | Fail-closed readiness projection for one required experiment cohort. |
| src | [ep-paper-run-preflight.py](./src/ep-paper-run-preflight.py) | 152 | ep-paper-run-preflight.py — EP paper-run 啟動前的三坑收斂檢查 (Lark.EP.PaperRunPreflightConverge.20260709). |
| src | [ep-pod-pin-discipline-lint.py](./src/ep-pod-pin-discipline-lint.py) | 153 | ep-pod-pin-discipline-lint — BH-side read-only lint for EP pod/pin constitution discipline. |
| src | [ep-owner-supersession-lint.py](./src/ep-owner-supersession-lint.py) | 166 | Fail closed on active text that revives EP/body owner as a permission gate.""" |
| src | [launcher.py](./src/launcher.py) | 32 | Node-local EP CLI binding to the accepted node-b PostgreSQL authority.""" |
| src | [ep_analytics.py](./src/ep_analytics.py) | 171 | EP Analytics MVP endpoints (P-Lark-27 Phase B, Arthur 2026-05-29 Q2=A). |
| src | [exp_assembler.py](./src/exp_assembler.py) | 678 | WB 實驗組裝台（Portal-Heron 2026-12-06）。 |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 62 | EP 架構 |
