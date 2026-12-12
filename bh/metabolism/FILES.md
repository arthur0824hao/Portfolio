# metabolism｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [raw-pattern-miner.py](./src/raw-pattern-miner.py) | 43 | raw 指令樣式探勘（PO-Heron r1542；Arthur 11-25 11:16 WB「應該如何改進metabolism 才能主動發現可優化之工作路徑 並將其自動化」）。 |
| src | [thread-history-metabolize.py](./src/thread-history-metabolize.py) | 109 | Thread History 四步代謝工具（PO-Heron 2026-11-16，R131L74/L75）。 |
| src | [todelete-consolidate.py](./src/todelete-consolidate.py) | 201 | Consolidate explicit old holding directories into the single Work/_to_delete.""" |
| src | [home-metabolism.py](./src/home-metabolism.py) | 153 | PO-Heron r1398: classify $HOME top-level entries for metabolism (Arthur 2026-11-22 13:02). |
| src | [disk.py](./src/disk.py) | 65 | Bounded volume sensors. No walks or network lookups. Personal counts come from named receipts.""" |
| src | [disk-md.py](./src/disk-md.py) | 11 | Local volume status. No old remote results relabelled with a new timestamp.""" |
| src | [bh-metab-apply.py](./src/bh-metab-apply.py) | 1454 | Librarian v1 requests: reversible, intent-first MOVE; never permanent DELETE. |
| src | [metabolism-run.py](./src/metabolism-run.py) | 169 | metabolism-run — the Q5 book-traversal metabolism orchestrator (P-Aster-378 Q5=A). |
| src | [bh-safe-unlink-core.py](./src/bh-safe-unlink-core.py) | 943 | bh-safe-unlink-core.py — batch trash/recover/purge implementation. |
| docs | [METABOLISM-MARKING-SPEC.md](./docs/METABOLISM-MARKING-SPEC.md) | 28 | BH 全量代謝規格 v3 |
