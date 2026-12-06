# nerve｜原始碼與文檔清單（自動產生）

由 [tools/bh_export.py](../../../tools/bh_export.py) 依 [tools/bh_export.json](../../../tools/bh_export.json) 從私人庫同步，不手改。負責席位：Portal-Heron。主機名、路徑、網域已換成代稱（node-a、`<WORK_ROOT>` 等）。

| 類別 | 檔案 | 行數 | 說明 |
|---|---|---:|---|
| src | [nerve-layer-compute.py](./src/nerve-layer-compute.py) | 2598 | V1 inventory and V3 computed single-registry nerve graph. |
| src | [nerve-manifest-lint.py](./src/nerve-manifest-lint.py) | 232 | Shared fail-closed resolver for source-observed nerve dependencies.""" |
| src | [opencode-bh-nerve-gate.py](./src/opencode-bh-nerve-gate.py) | 678 | Repo-local OpenCode bash admission gate. |
| src | [dynamic-nerve-engine.py](./src/dynamic-nerve-engine.py) | 812 | Opt-in prototype for a typed, identity-fenced BH nerve recipe. |
| src | [bh-glossary-propose.py](./src/bh-glossary-propose.py) | 141 | Send a glossary proposal to Finch without authoring incomplete canonical terms. |
| src | [bh-glossary-obsidian.py](./src/bh-glossary-obsidian.py) | 77 | bh glossary 的 Obsidian 層（PO-Heron r1660）。 |
| src | [glossary-ssot-crosswalk.py](./src/glossary-ssot-crosswalk.py) | 183 | Compare the published BH glossary addresses (ACP SSoT vs .bh/docs/bh-terminology.md) without choosing an authority. |
| src | [nerve-registry-add.py](./src/nerve-registry-add.py) | 129 | nerve-registry-add — flock-safe, auto-quoting append to .bh/registry/nerve-registry.yaml. |
| src | [nerve-index-regen.py](./src/nerve-index-regen.py) | 310 | nerve-index-regen — 每個 session 載入的神經索引，列了 78 條。真實有 313 條。 |
| src | [nerve-report.py](./src/nerve-report.py) | 123 | nerve-report — the reporting half of the W22Execute Q3 帳本 (Woodpecker-22 Q3=A: caller+exit+nerve-report, |
| docs | [ARCHITECTURE.md](./docs/ARCHITECTURE.md) | 42 | Nerve 架構 |
