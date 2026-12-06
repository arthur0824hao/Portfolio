# hooks｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [husk-stop-hook.sh](./src/husk-stop-hook.sh) | 311 | husk-stop-hook.sh — 合併 Stop-hook gate (finch-375 Q4=A + Arthur 2026-06-13 14:32 husk-stop-hook). |
| src | [husk-enforce-core.sh](./src/husk-enforce-core.sh) | 154 | husk-enforce-core.sh — runtime-AGNOSTIC husk enforce decision (BH.Husk.CrossRuntimeEnforcement §5.1). |
| src | [endstate-guard.sh](./src/endstate-guard.sh) | 279 | endstate-guard.sh — Stop-hook 模組：收尾訊息必須合乎【現行】Arthur-facing 輸出契約。 |
| src | [pretool-bash-group-dispatch.sh](./src/pretool-bash-group-dispatch.sh) | 172 | pretool-bash-group-dispatch.sh — live canonical CC dispatcher |
| src | [pretool-bash-group-dispatch-core.py](./src/pretool-bash-group-dispatch-core.py) | 401 | Single-process core for the live Bash-group PreToolUse dispatcher. |
| src | [pretool-memory-first.sh](./src/pretool-memory-first.sh) | 10 | WORK_ROOT="${WORK_ROOT:-<WORK_ROOT>}" |
| src | [pretool-three-book-preedit.py](./src/pretool-three-book-preedit.py) | 168 | pretool-three-book-preedit — finch-376 Q2=A (Arthur 2026-06-13 已答). |
| src | [pretool-clobber-family-guard.sh](./src/pretool-clobber-family-guard.sh) | 119 | pretool-clobber-family-guard.sh — refuse WHOLE-TREE-destructive git ops that clobber concurrent |
| src | [bh-rm-approval-hook.sh](./src/bh-rm-approval-hook.sh) | 98 | bh-rm-approval-hook.sh — direct delete gate for Claude Code. |
| src | [compaction-state.py](./src/compaction-state.py) | 427 | compaction-state.py — make context compaction a VISIBLE seat state. |
| src | [injection-surface-stop-hook.sh](./src/injection-surface-stop-hook.sh) | 195 | injection-surface-stop-hook.sh — Q3=D(a) session-local Stop-hook (Woodpecker-62 wpt-bundle node |
| src | [canon-store-miss-ledger.sh](./src/canon-store-miss-ledger.sh) | 140 | canon-store-miss-ledger.sh — LOG-ONLY Stop hook (P-Finch-299 item-4, passive-ledger architecture). |
| src | [defer-excuse-advisory.sh](./src/defer-excuse-advisory.sh) | 150 | defer-excuse-advisory — Finch.BH.DeferExcuseArticulationDebtHookCalibration.20260722 ADVISORY Stop-hook. |
| src | [posttool-unified-log.sh](./src/posttool-unified-log.sh) | 88 | posttool-unified-log.sh — universal PostToolUse result/duration capture (P-Lark-109, Arthur A/C/A). |
| docs | [hooks.structure-book.md](./docs/hooks.structure-book.md) | 190 | Hooks Structure Book |
| docs | [hooks.operator-book.yaml](./docs/hooks.operator-book.yaml) | 125 | module: hooks |
| docs | [hooks.metabolism.yaml](./docs/hooks.metabolism.yaml) | 95 | hooks.metabolism.yaml — hooks body 代謝書（三件式神經書的第四本） |
