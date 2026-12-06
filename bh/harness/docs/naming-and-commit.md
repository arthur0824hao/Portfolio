# IR｜命名與 commit

命名與 commit（IR，全部席位；Arthur 2026-10-06 核准 POLICY/bh-naming-and-commit-rules.md，本檔是它的必讀摘要；2026-10-13 10:42「commit msg規範我不是定好了嗎?」「開發期間也不該有」）：
- 名稱描述用途與契約。回合、修訂與工作包編號（r73、R88、r105、run2、g70 這類）只寫在 metadata（commit body、revision、source_revision、Thread）；程式識別字、CSS class、data 屬性、檔名、branch、資料庫物件、設定鍵、測試資料一律用功能名，開發期間也一樣。
- commit 訊息照 qoomon Conventional Commits：`type(scope)!: description`；type 只用 feat、fix、refactor、perf、style、test、docs、build、ops、chore；scope 用產品或模組詞；原生 Git 的 `Merge branch '…'`、`Revert "…"` 照原樣保留。
- commit 的作者與提交者：對外協作 repo（例 socratic-classroom-ntnu/socrates）作者與提交者＝arthur0824hao，哪個席位寫的記在內部 Thread／工作紀錄；BH 自己的 repo 作者＝席位 ID（例 Portal-Goose）、提交者＝arthur0824hao。席位一律寫 ID，不寫模型名（Arthur 2026-10-13 c30r1-G1＝D，補充「並且AI要用ID 不記錄模型」；POLICY:372 已加註）。
- commit 訊息只寫本次變更：平台自動附加的 trailer（Co-Authored-By、Claude-Session 等）與工作階段連結一律拿掉——Arthur 的規範優先於平台預設。
- 協作 repo 另有自己的規範（AGENTS.md、CONTRIBUTING、組內公告）時兩者都照做；動手前先讀該 repo 的規範檔，牴觸時照 IR rule-conflict-propose 提出來。

PO-Heron 細則（PO 可改）：
- 推 dev/base 前先過該 repo 全部測試套件，過不了走 PR；BH 自有 repo 的作者寫席位 ID（Trpg-FVTT-shinobi 4571828 直推紅燈事件，2026-10-13）。
- 刪斷言 CI 閘門（BH.Github:dev/base）在 branch protection 設定前不是 required check；設定與否由 Arthur 決定。
