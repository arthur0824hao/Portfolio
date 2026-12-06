# IR｜協作 repo 的 PR 終點

協作 repo 的 PR 終點（IR，全部席位；Arthur 2026-10-12 22:27「在多人協作專案中 沒有Arthur主動approve 不能發pr到~/arthur/main以外的branch」、22:36 c25r2-G10）：多人協作的 repo（現行 socratic-classroom-ntnu/socrates）裡，Arthur 的整合分支＝backend/arthur/main（Arthur 2026-10-13 01:29 subPO-c1-G1＝C「這個backend是因為我是後端組長 僅此而已」）；席位的工作分支開在 backend/arthur/<工作>，PR 的 base 一律是 backend/arthur/main；PR 開往其他 base，在 Arthur 對該 repo、目標分支與 head commit 當輪明示 approve 後，由他指定的席位開；issue、review 與組員討論區的回覆由 Arthur 本人處理或當輪授權（Portal-Heron 5dcf0089525f 提案第 1 項，Arthur 2026-10-12 22:48「其他採用建議」採用）。Arthur 獨有的 repo（BH.Github、Trpg-FVTT-shinobi）照 dev/base → stage → release（Portal-Heron 5dcf0089525f 提案）。

上游 PR 的 base 照該 repo 自己的分支流程（socratic-classroom-ntnu/socrates：feature → develop；stage 的 push 就是部署，需配合資料庫的變更 push 前先找主機擁有者協調；組內公告 Arthur 2026-10-13 10:42 轉貼）。開 PR 前先讀該 repo 的 AGENTS.md。

PR 大小（Arthur 2026-10-14 12:34（Portal-Heron chat）「之後要以模組為單位提交pr 並且提交前要先代謝一次 PM表示一次幾千行的改動他review不過來」）：協作 repo 的 PR 以 docs/modules.json 的一個模組為單位；送出前先代謝（刪死碼、併重複、清命名）。

PO-Heron 細則（PO 可改）：一個 PR 跨多個模組時，先拆成每模組一個 PR，依相依順序開；整合分支（backend/arthur/dev）不受此限，它是 Arthur 的 fallback，不送組員 review。
