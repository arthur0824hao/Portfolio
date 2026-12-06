# workbench｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [app_factory.py](./src/app_factory.py) | 22 | Small dependency container used by the Workbench app factory seam.""" |
| src | [route_registry.py](./src/route_registry.py) | 40 | Bounded route-registration seam for the Workbench app factory.""" |
| src | [resilient_provider.py](./src/resilient_provider.py) | 244 | Non-blocking single-flight provider cache for Workbench request paths. |
| src | [seat_target_worktree_projection.py](./src/seat_target_worktree_projection.py) | 709 | Same-generation read contract for the Workbench Target and Work trees. |
| src | [obsidian_projection.py](./src/obsidian_projection.py) | 73 | Path-safe, read-only access to the canonical Obsidian Work projection.""" |
| src | [agent_state.py](./src/agent_state.py) | 554 | Agent state module — shared logic for idle detection, duration tracking, countdown. |
| src | [hook_store.py](./src/hook_store.py) | 106 | Bounded Workbench Hook Store mutation and adapter-render contract.""" |
| src | [manual_transfer.py](./src/manual_transfer.py) | 205 | Pure response normalization for the authenticated Workbench manual-transfer route.""" |
| src | [kestrel_fleet.py](./src/kestrel_fleet.py) | 141 | Kestrel fleet card backend logic (Woodpecker.Workbench.KestrelFleetSeatCard.20260805). |
| src | [checkup.py](./src/checkup.py) | 162 | Checkup panel router (Finch 2026-06-15; CheckupTab WPT, Arthur「加一個tab我要看問卷」). |
| src | [goals_board.py](./src/goals_board.py) | 113 | Goals board canonical WPT true-root read model — API wiring. |
| src | [hang_watchdog.py](./src/hang_watchdog.py) | 108 | Hang-watchdog exact-reason projection router. |
| src | [bounded_probe_status.py](./src/bounded_probe_status.py) | 102 | Bounded diagnostic probe resource-status router. |
| src | [skills.py](./src/skills.py) | 266 | Skills panel router (P-Lark-100, Arthur Q1=C/Q2=A+C/Q3=A; Lark design / Finch impl). |
| src | [themes.py](./src/themes.py) | 33 | Themes router — file-based drop-in themes (finch-355 Q1=B theme-as-file). |
| src | [test_resilient_provider.py](./src/test_resilient_provider.py) | 140 | Build a deterministic host fixture from the roster SSoT, not a copied seat list.""" |
| src | [test_seat_target_worktree_projection.py](./src/test_seat_target_worktree_projection.py) | 262 | Focused contract tests for the Workbench Target/Work same-generation read model.""" |
| src | [test_obsidian_projection.py](./src/test_obsidian_projection.py) | 53 | Tests for the read-only Workbench Obsidian projection helper.""" |
| src | [test_hook_store.py](./src/test_hook_store.py) | 66 | TDD contract for the authenticated Workbench Hook Store toggle.""" |
| src | [test_manual_transfer.py](./src/test_manual_transfer.py) | 155 | Backend PAT for manual-transfer response normalization.""" |
| src | [purge.py](./src/purge.py) | 391 | WB 首頁「清除」：刪掉所有 BH 節點上的 _to_delete（Portal-Heron 2026-12-06，Arthur 定案；按鈕本身就是授權）。 |
| src | [purge-widget.js](./src/purge-widget.js) | 80 | /* WB 首頁「清除」按鈕（Portal-Heron 2026-12-06）。放法：首頁加 <div id="bh-purge"></div> 與 <script src="/static/purge-widget.js" defer>< |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 87 | Workbench 架構 |
