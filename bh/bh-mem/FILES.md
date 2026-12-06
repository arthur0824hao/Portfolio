# bh-mem｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [bh-memory.sh](./src/bh-memory.sh) | 558 | WORK_ROOT="${WORK_ROOT:-$HOME/Work}" |
| src | [memory-dream.sh](./src/memory-dream.sh) | 15 | SCRIPT_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)" |
| src | [memory-dream.py](./src/memory-dream.py) | 490 | BH Dream memory metabolism nerve. |
| src | [bh-memory-tag-validate.sh](./src/bh-memory-tag-validate.sh) | 5 | SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)" |
| src | [bh-memory-tag-validate.py](./src/bh-memory-tag-validate.py) | 73 | try: |
| src | [memory-explain.py](./src/memory-explain.py) | 181 | memory-explain.py — retrieval TRAJECTORY for bh-memory search (Finch.BH.MemorySearchRetrievalTrajectory). |
| src | [memory-obsidian-mirror.py](./src/memory-obsidian-mirror.py) | 277 | memory-obsidian-mirror — W-35 Q1=A/Q2=A: one-way Work-memory → Obsidian knowledge-mirror vault. |
| src | [memory-schema-apply.sh](./src/memory-schema-apply.sh) | 101 | memory-schema-apply.sh — reapply / drift-gate the tracked Work-memory lifecycle DB functions. |
| src | [husk-memory-sync.py](./src/husk-memory-sync.py) | 732 | husk-memory-sync.py — bring CC-husk-local memory (`~/.claude/projects/<proj>/memory/*.md`) into the |
| src | [embedding-v2-backfill.py](./src/embedding-v2-backfill.py) | 114 | embedding-v2-backfill.py — dual-column embedding upgrade backfill (dream ICD Q5=B, Arthur 2026-06-19). |
| src | [skill-cache-query.sh](./src/skill-cache-query.sh) | 21 | Query bh_skill_cache in Work-memory. |
| src | [workmem_pg.py](./src/workmem_pg.py) | 214 | workmem_pg — resolve THIS host's own Work-memory PostgreSQL route. |
| src | [bh-memory-recall.py](./src/bh-memory-recall.py) | 98 | bh-memory-recall.py — gam-jit multi-angle memory recall PILOT (corvus-17 GAM adoption; Finch 2026-06-11). |
| src | [memory-rehydrate.py](./src/memory-rehydrate.py) | 296 | Read-only typed-pointer source rehydration for Work-memory.""" |
| src | [memory-tier-inject.py](./src/memory-tier-inject.py) | 130 | memory-tier-inject — emit role_bundle (L1) + CS always-set (curated full + index) for a role. |
| src | [memory-timescale.py](./src/memory-timescale.py) | 185 | Read-only capsule/notes/transcript projection over Work-memory.""" |
| src | [mem_work.py](./src/mem_work.py) | 27 | SCRIPT_DIR = Path(__file__).resolve().parent |
| docs | [memory-scripts.structure-book.md](./docs/memory-scripts.structure-book.md) | 137 | memory-scripts — Structure Book |
| docs | [memory-scripts.wire-book.yaml](./docs/memory-scripts.wire-book.yaml) | 344 | module: memory-scripts |
| docs | [memory-scripts.operator-book.yaml](./docs/memory-scripts.operator-book.yaml) | 122 | module: memory-scripts |
| docs | [memory-scripts.metabolism.yaml](./docs/memory-scripts.metabolism.yaml) | 85 | memory-scripts.metabolism.yaml — memory-scripts body 代謝書（三件式神經書的第四本） |
| docs | [memory-backend.structure-book.md](./docs/memory-backend.structure-book.md) | 131 | memory-backend — Structure Book |
| docs | [memory-backend.wire-book.yaml](./docs/memory-backend.wire-book.yaml) | 156 | module: memory-backend |
| docs | [memory-backend.operator-book.yaml](./docs/memory-backend.operator-book.yaml) | 150 | module: memory-backend |
| docs | [schema-diagram.md](./docs/schema-diagram.md) | 495 | Memory System Schema |

這次沒有公開 4 個檔（只列檔名與原因，不列內容）：

- `src/mem.py`：超過 200 KB
- `src/init.sql`：非文字檔
- `src/migrate-v2-postgres-first.sql`：非文字檔
- `src/migrate-v3-memory-metabolism.sql`：非文字檔
