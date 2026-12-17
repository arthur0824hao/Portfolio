# workbench｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [app_factory.py](./src/app_factory.py) | 22 | Small dependency container used by the Workbench app factory seam.""" |
| src | [route_registry.py](./src/route_registry.py) | 40 | Bounded route-registration seam for the Workbench app factory.""" |
| src | [resilient_provider.py](./src/resilient_provider.py) | 273 | Non-blocking single-flight provider cache for Workbench request paths. |
| src | [seat_target_worktree_projection.py](./src/seat_target_worktree_projection.py) | 713 | Same-generation read contract for the Workbench Target and Work trees. |
| src | [obsidian_projection.py](./src/obsidian_projection.py) | 73 | Path-safe, read-only access to the canonical Obsidian Work projection.""" |
| src | [agent_state.py](./src/agent_state.py) | 880 | Agent state module — shared logic for idle detection, duration tracking, countdown. |
| src | [checkup.py](./src/checkup.py) | 192 | Checkup panel router (Finch 2026-06-15; CheckupTab WPT, Arthur「加一個tab我要看問卷」). |
| src | [goals_board.py](./src/goals_board.py) | 120 | Goals board canonical WPT true-root read model — API wiring. |
| src | [hang_watchdog.py](./src/hang_watchdog.py) | 109 | Hang-watchdog exact-reason projection router. |
| src | [bounded_probe_status.py](./src/bounded_probe_status.py) | 86 | Bounded diagnostic probe resource-status router. |
| src | [skills.py](./src/skills.py) | 270 | Skills panel router (P-Lark-100, Arthur Q1=C/Q2=A+C/Q3=A; Lark design / Finch impl). |
| src | [themes.py](./src/themes.py) | 33 | Themes router — file-based drop-in themes (finch-355 Q1=B theme-as-file). |
| src | [test_resilient_provider.py](./src/test_resilient_provider.py) | 188 | Build a deterministic host fixture from the roster SSoT, not a copied seat list.""" |
| src | [test_seat_target_worktree_projection.py](./src/test_seat_target_worktree_projection.py) | 262 | Focused contract tests for the Workbench Target/Work same-generation read model.""" |
| src | [test_obsidian_projection.py](./src/test_obsidian_projection.py) | 53 | Tests for the read-only Workbench Obsidian projection helper.""" |
