# bh-cns｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：PO-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [component_registry.py](./src/component_registry.py) | 251 | def component_registry_dir(root: Path) -> Path: |
| src | [cron_registry.py](./src/cron_registry.py) | 236 | atomic_write_yaml, |
| src | [knowledge_registry.py](./src/knowledge_registry.py) | 228 | def knowledge_registry_dir(root: Path) -> Path: |
| src | [consciousness_registry.py](./src/consciousness_registry.py) | 170 | def consciousness_registry_dir(root: Path) -> Path: |
| src | [neural_registry.py](./src/neural_registry.py) | 96 | def _load_yaml(path: Path) -> dict[str, Any]: |
| src | [memory_component.py](./src/memory_component.py) | 136 | def _work_root() -> Path: |
| src | [registry_support.py](./src/registry_support.py) | 198 | REQUIRED_W3_FIELDS = ( |
| src | [test_component_registry.py](./src/test_component_registry.py) | 122 | SKILL_ROOT = Path(__file__).resolve().parents[1] |
| src | [test_cron_registry.py](./src/test_cron_registry.py) | 222 | SKILL_ROOT = Path(__file__).resolve().parents[1] |
| src | [test_behavior_registry.py](./src/test_behavior_registry.py) | 176 | SKILL_ROOT = Path(__file__).resolve().parents[1] |
| docs | [architecture.md](./docs/architecture.md) | 168 | BH-CNS Architecture |
| docs | [bh-cns-plugin.structure-book.md](./docs/bh-cns-plugin.structure-book.md) | 135 | BH-CNS Plugin Structure Book |
| docs | [bh-cns-plugin.operator-book.yaml](./docs/bh-cns-plugin.operator-book.yaml) | 76 | module: bh-cns-plugin |
| docs | [bh-cns-plugin.wire-book.yaml](./docs/bh-cns-plugin.wire-book.yaml) | 102 | module: bh-cns-plugin |

這次沒有公開 6 個檔（只列檔名與原因，不列內容）：

- `src/bh-cns`：非文字檔
- `src/behavior_registry.py`：掃描命中：openai-like-key
- `src/immune_registry.py`：掃描命中：openai-like-key
- `src/test_cli_smoke.py`：掃描命中：openai-like-key
- `docs/README.md`：掃描命中：openai-like-key
- `docs/SKILL.md`：掃描命中：openai-like-key
