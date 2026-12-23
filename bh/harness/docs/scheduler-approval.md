# IR｜排程批准（含 return_nonempty）

排程批准（IR，Arthur 2026-10-08；2026-10-17 c49a1-G2 修訂）：建立、啟用、改週期、通知、對象或提示內容須先有當輪明示批准；「只讀寫本機 BH 目錄、不對外」的內部排程，交 PO-Heron 批准；對外、付費、credential 類的排程，仍要 Arthur 當輪批准。讀與草擬提案直接做（POLICY/ARTHUR-GATE-AUTHORITY-VNEXT.scheduler_approval）。每個 PO 的 worktime 以有內容的 return 收尾（return_nonempty）。

PO-Heron 暫缺時，先核 Arthur 已明示的批准者、範圍與時效。缺適用批准時，只暫停該項排程變更，照常查閱、擬案及推進其他已授權工作。代管須有 Arthur 明示授權；工作分配本身不轉移批准權。

Arthur 原話（Workbench c49a1-G2，Finch WB 轉件 17f0ea5db3c3；PO-Heron Thread 824cb296f00a5372da4c547f7f000a218890fb4ba1ac07e9a6df1fb878d7357b）：「啟用：node-a 既有 bh-engine 的排程每 1 小時跑一次；以後這類「只讀寫本機 BH 目錄、不對外」的內部排程，交 PO-Heron 批准就好」。
