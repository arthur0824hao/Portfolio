# core｜BH 的基礎腳本

其他模組執行時都靠這一層：開機復原、排程派送、健康彙整、資料庫備份與生命週期、日誌保留、偵測同一件事被反覆觸發（storm）。任何一支壞掉都會牽連很多模組，所以列為最高等級。

```mermaid
flowchart TD
    A["boot-recover.sh：主機開機後把服務帶回來"] --> B["bh-cns-cron-dispatcher.py：依登記表派送排程"]
    B --> C["各模組的定期工作"]
    C --> D["bh-health-aggregate.py：彙整健康狀態"]
    C --> E["bh-storm.sh：同一事件短時間重複觸發就攔下"]
    C --> F["bh-pg-backup.sh／bh-pg-lifecycle.sh：資料庫備份與啟停"]
```

## 跟誰接

- 排程與健康檢查的登記表在 [bh-cns](../bh-cns/README.md)，這裡的派送程式照表執行。
- 代理用的工具請求經 bh-action 進來，執行面見 [bh-engine](../bh-engine/README.md)。
- 整理舊資料的規則見 [代謝](../metabolism/README.md)。

[回子系統索引](../README.md)
