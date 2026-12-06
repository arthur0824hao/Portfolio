# bh-mem｜代理共用的長期記憶

每個代理學到的教訓、做過的決定、使用者的原話，都寫進同一個 PostgreSQL 資料庫（`Work-memory` 的 `agent_memories` 表）。下一個接手的代理先查這裡，再動手。

```mermaid
flowchart TD
    A["代理：bh-memory.sh store"] --> B["依席位選登入身分 agent_&lt;席位&gt;"]
    B --> C["mem.py 寫入 agent_memories"]
    C --> D["回傳 memory id"]
    E["代理：bh_mem_query／bh-memory.sh search"] --> F["全文＋模糊＋時間排序融合"]
    F --> G["候選紀錄（不等於已驗證的答案）"]
```

## 跟誰接

- 寫入：`bh-memory.sh store`。每個席位用自己的資料庫登入身分寫，紀錄上記著是誰寫的；沒有身分或沒有權限就直接失敗，不會改用別人的身分。
- 讀取：bh-engine 的 `bh_mem_query`，或命令列 `bh-memory.sh search`。
- 使用者原話一律存成 `arthur-canon` 類，規則寫回 [Harness](../harness/README.md)。
- 整理：memory-dream 定期找重複與過時的紀錄，排進待審清單，不自動刪。

## 實際紀錄

12/6 一個席位寫記憶失敗，原因是資料庫裡沒有它的登入身分。補建身分後，先代存它累積的 7 條，再讓它自己寫。同一天發現各席位把教訓寫進了平台自帶的記憶，而不是這裡；全部搬回後，規則改成「記憶一律寫 bh-mem，平台記憶只放指向 memory id 的指標」，並在回報檢查裡加了一條：提到寫記憶卻沒附 memory id 就不放行。

[回子系統索引](../README.md) · [Harness](../harness/README.md) · [Thread](../thread/README.md)
