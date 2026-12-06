# bh-cns｜各模組的登記表

BH 有很多定期工作、元件和規則檔。bh-cns 把它們登記在同一套表裡：有哪些排程、各元件怎麼檢查健康、哪些檔案的內容被改過（比對雜湊）。登記表只負責記錄和檢查，不替代理做決定。

```mermaid
flowchart TD
    A["bh-cns cron：排程登記與實際排程的對照"] --> R["登記表"]
    B["bh-cns component：元件與健康檢查指令"] --> R
    C["bh-cns behavior：檔案雜湊，改過就報"] --> R
    R --> D["core 的排程派送與健康彙整照表執行"]
```

## 跟誰接

- 排程真正執行在 [core](../core/README.md)。
- 第一個登記的元件是共用記憶 [bh-mem](../bh-mem/README.md)。

[回子系統索引](../README.md)
