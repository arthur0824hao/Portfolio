# web-gateway｜從外面連進 Workbench 的入口

Workbench 只在主機本地開著。這裡用一條加密通道把它接到外部網址，讓人在主機外也能打開；一支定期檢查的腳本發現通道斷了就重啟它。通道設定檔含憑證位置與網址，不公開，這裡只放檢查腳本。

```mermaid
flowchart LR
    U["瀏覽器"] --> E["通道服務的邊緣節點"]
    E --> T["主機上的通道程式"]
    T --> W["Workbench（本地）"]
    K["gateway-keepalive.sh（定期）"] -->|"檢查是否還在、斷了就重啟"| T
```

## 跟誰接

- 連進來之後看到的是 [Workbench](../workbench/README.md)。
- 檢查腳本由 [core](../core/README.md) 的排程派送。

[回子系統索引](../README.md)
