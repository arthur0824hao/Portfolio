# IR｜模組責任與前後端解耦

模組責任（IR，全部席位）：
- Arthur 2026-10-13 15:18「好 那我說前後端解藕 並且兩端都要模組化  前端給Heron|Design.G|PO.G後端給Domain.G  這樣還有上下游問題?」
- Arthur 2026-10-13 15:31「那就這樣 每次有新模組出現 都要先劃好default負責人 視覺優先給那些  後端優先給domain.G  責任以模組為單位 然後可以改動不是自己的模組 但是若default 負責人不是他 就要讓default負責人審過 模組的責任劃分由PO決定 如果這樣還有爭議就ThreadArthur」
- Arthur 2026-10-14 14:40「我希望把後端架構也變成H side的  這樣G就只要填就好了因為我發現目前主要在繞路在自主搞事加一堆測試的都是domain G  你怎麼看?」（PO-Heron 贊成並寫入；c37f-G1 回件格式照建議採 A）
- Arthur 2026-10-14 18:56（PO-Heron chat，c39i-G2）「可以 btw husk那邊也一樣 prime的手下卡太久 prime要主動去收了處理」
- Arthur 2026-10-14 18:56（PO-Heron chat，c39i-G3）「BH 本體的架構規格應該要是跟subPO.G對標的subPO.H  而你是全域架構規格的總管才對」（BH 本體部分已由 20:08 取代）
- Arthur 2026-10-14 20:08（PO-Heron chat）「先把BH架構規格歸回你身上吧」（BH 本體架構規格歸回 PO-Heron）

PO-Heron 細則（PO 可改）：
- 每個模組登記三個角色：架構負責人＝該 domain 的 Heron 席（BH 本體＝PO-Heron，實作 subPO-Goose；跨 domain 一致性由全域架構規格總管 PO-Heron 審）；前端實作＝Heron 席（視覺亦由該 Heron 席負責，R131 C32 Design-Goose 退役；指揮與驗收另列 PO-Goose）；後端實作＝domain Goose 席。
- 後端架構規格由架構負責人寫：模組邊界、API 與資料契約（產生的型別、view model、可用動作與理由）、驗收測試清單；一次寫完整一個模組。domain Goose 照規格實作，測試＝清單上的驗收測試＋該 repo 完整測試套件；規格外的想法寫一段提案寄架構負責人。
- 順序＝視覺稿與後端架構規格 → 後端實作與驗收測試 → 前端接線；前端缺資料時更新後端架構規格再交實作。
- 一個改動跨多個模組時，各模組負責人審自己那一段；default 負責人超過一個 circuit（門檻 PO 可調）仍待審時，由劃分責任的 PO 代審；仍有爭議寄 Thread 給 Arthur。劃分 PO＝該 domain 的指揮 PO（BH 基建＝PO-Heron）。
- 模組清單寫在各 repo 的 docs/modules/README.md（或 docs/modules.json）；CI 擋前端手寫 API 型別、後端改契約須同 PR 重產型別。BH 自有 repo 直接適用；外部協作 repo 的 CI 與文件位置需組內同意。
