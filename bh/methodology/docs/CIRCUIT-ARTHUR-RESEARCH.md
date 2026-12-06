# circuit:arthur_research｜L2 流程 v5（v5：Arthur 2026-11-18 16:03 core problem／reason set；v4 定案：Arthur 2026-11-06 11:47「此為定案 請固化」；v3 定案 2026-11-06 00:47；2026-11-16 原條調整：設計檔生命週期）

來源：
- v5：Arthur 2026-11-18 16:00「我們現在很強調proposed method」、16:03「但另一個需要被強調的應該是core problem 也就是你們應該要提出當前有哪些問題，具體化的表述 如果是專案或研究或系統也可用figma輔助表示，並找出導致core problem set(可能有多個）的每條 原因都是什麼。這就是我希望的 在 study circuit 中的想法agenda ，所以對study circuit更新是要先做的，然後我希望diffuse到其他方面，最近一直有很多問題在撞 但其實我都不清楚每個問題它到底是什麼reason set導致的」；14:51「你們都能啟動實驗 好嗎」（R131L105）。
- 11-16 調整：Arthur 2026-11-16 15:17（Study-Heron chat）「我說的更新都是建立在舊有制度上 不是直接以我說的重建喔 比如finale當然是在實作之後 你要把東西收斂起來 不能有到處散落」「應該是在master創建 然後代謝時完整搬到對應design中 如果日後需要用到 也應該要完整搬回master中 如果檔案處理工具有缺失 就去修bh-engine.Figma」（Study-Heron r716 更正 r715）。
- v4：Arthur 2026-11-06 11:47（Study-Heron chat）「btw  circuit panel格式更新 現在規範是 init完要有預計改動與當前狀態 的兩張架構圖 那之後finale要有"實際改動"架構圖  數值的更新 評估器的更新都要included  此為定案 請固化」
- v3：Arthur 2026-11-06 00:42（Study-Heron chat）「research circuit微調一下  讓我認可那邊 改成你要做出一個proposed method(也就是你給的 改動後的架構圖) 並向我說明你為什麼覺得這個可行 建議要基於前一forage階段 與過去loop的成果做」
- v3 補：Arthur 2026-11-06 00:47「基本上三張圖還是要included in 認可卡啦  好了 定案 固化吧」
- v2：Arthur 2026-10-30 22:41（init＋finale 改法，瀑布式、可隨時跳 finale）。v2 原檔 OB:BH/TEMP/Study-Heron/circuit/arthur_research-L2.v2.md 由本檔取代（OB:BH/TEMP 只出不進，原檔不再改，待代謝）。
- 對齊：Harness CONTRACTS/CIRCUIT.json（init → agenda × N → finale → 下一個 init）。
- 通用規格（R131L109；Arthur 2026-11-19 11:31「錯 正確是你把study專用的代謝出來 變成通用版 再bp回去讓study引用」）：proposed.* 的通用規格在 CONTRACTS/PROPOSED.md（core problem set、reason set、method 與模組對準、三圖時間序列、architecture、flow、可行性、break、milestone、熱頁、L0／L1 圖層）。本檔的 A1、A2、panel v4 是它在研究 circuit 的實例；兩者相異時以 PROPOSED.md 為準，研究專屬的部分（forage F1–F5、model.L1 架構節、訓練過程面板、EP 登記、agenda 位置）以本檔為準。
- forage F6 論文反推（R131L110；Arthur 2026-11-19 12:04、12:07 經 WB「每篇論文可以看看他的related work 還有引用的部分  把脈絡摸出來或許可以找到有用的東西 / 另外可以反推看看他們的init proposed method」「研究都是有問題就修有問題就修  如果能反推回原method  然後我們對同樣的problem set找reason set 跟他們實際最後的final method去看 / 比如這個問題解決手法是否可以解決另一個problem / 或是這邊是不是有另一種改法 / 或是這個problem是否可以挑另一個reason解決等等等」）：A1 forage 對每篇主要論文在 F1–F5 之外加做 F6：(1) 脈絡：讀 related work 與引用（它往前引誰、往後被誰引），把演進脈絡接進 F1 演進鏈；(2) 反推：從作者的 final method 反推他們的 init proposed method——最初的 problem 與 reason、中途為什麼修、修了什麼，附依據並標「推論」；(3) 同 problem set 對照：用我們的 core problem set 自己列 reason set，再對照作者 final method 實際解掉哪些 reason、漏了哪些；(4) 交叉：這個解法能不能解我們另一個 problem、同一處有沒有另一種改法、同一個 problem 能不能改從另一個 reason 下手。(3)(4) 的結果填進 F4 介入點地圖，成為 A1 想法討論的候選；研究本來就是有問題就修，所以反推的重點是作者「修的過程」，不只最後的方法。

與 arthur_learning（School-Heron）分開；本 circuit 只管研究。
- commander：Study-Heron｜member：Study-Goose｜contributor：husk（Owl、Raven、EP worker）｜learner＝Arthur
- round 記為 arthur_research:<線>-L<n>-<phase>，phase ∈ {init, A1, A2, A3, finale}

## 結構（瀑布式）
init → A1 想法（含 forage） → A2 proposed method → A3 執行 → finale → 下一 loop 的 init；任何 phase 都可跳 finale 再回 init。

需要 Arthur 的 agenda 只有 A1 想法（討論 forage 與過去實驗結果）與 A2 認可（R131L99；Arthur 2026-11-17 BH-526「其他」欄「那就照建議  一樣自己推到agenda.認可  在circuit中需要human的agenda應該只有 agenda.想法  agenda.認可 / 想法才是討論forage與之前實驗結果的agenda  init不是選方向的agenda」；取代 2026-10-30 22:41「init 與 Arthur 討論 L0／L1／L2 與可行方向」）。init、A3、finale 由 Study-Heron／Study-Goose 自行推進；Arthur 在想法或認可時可推翻 init 選的方向。方向牽涉 Arthur gate（新資源／憑證、付費、主機拓撲）時仍先問。

| phase | Arthur 輸入 | 定案條件 | Study-Heron 交付 | 推進者 |
|---|---|---|---|---|
| init | 上一 loop finale 輸入包 | Study-Heron 先列本線目標、我們的方法、baseline 與來源座標（WORKTIME road_goal_readback；Arthur 2026-11-18 08:19「去找清楚A線的目標 然後瀑布回init」），再回顧本線 L0／L1／L2 並自行選定方向（先斬後奏，不開方向卡） | 方向候選表（每個附依據）＋選定方向＋未選方向理由＋**兩張架構圖：當前狀態、預計改動**（見下方「架構圖 panel v4」）；新 proposed method 框架放在 Master 舊三圖第一圖旁 | St.H |
| A1 想法 | arthur.return(想法) | 著眼點與 forage 範圍定案 | forage v1 五項（R131L95；Arthur 2026-11-17 09:16「你要提取的是做研究的方法 比如你的forage階段就應該要有對應的升級」）：F1 演進鏈、F2 公式卡（全域／局部理解、放這裡對不對、符號合理性）、F3 主張–證據對帳、F4 介入點地圖（缺口附檢索紀錄）、F5 口述檢核，規格 OB:Study/Design/研究方法-forage-v1.md；讀論文照 OB:School/_teach-kit/READING.md 的泛讀／精讀與博士讀法 → St.G 回報；本席驗收；就 Master 左邊舊三圖討論本輪怎麼做，可多輪 | St.G＋Arthur |
| **A2 proposed method（v3 改）** | arthur.return(forage.result) | **Arthur 認可 proposed method**：本 loop 要怎麼改、為什麼可行 | 見下方「A2 交付」 | St.H 提案＋St.G 補證據＋Arthur 認可 |
| A3 執行（迴圈） | arthur.return(plan_exec.result) | 照 proposed method 跑；困難與調整 | 開始時把舊三圖完整搬回該 road 設計檔；每次交件標與 proposed method 的差異；EP 登記假設 | St.G＋husk；到 break 或達成 milestone |
| finale | finale 或 break（一律在實作之後） | 收集本 loop 所有結果，收斂所有產物、不散落 | **「實際改動」架構圖**（含數值更新、評估器更新）＋下一 loop init 輸入包（結果、決策、待驗、教訓、未選方向）；OB L0／L1／L2 代謝 | St.H＋St.G |

## A1 交付：core problem set 與 reason set（v5）
A1 想法除 forage v1 五項外，必交下列兩項；缺任一項不進 A2。
1. **core problem set**：本線當前有哪些問題，可以多條。每條一句具體表述：現象是什麼、發生在哪個模組或哪個實驗、量到的數字與分母（附 EP id／檔案座標）。不寫「效果不好」這種話。在該線 Figma Master 用一張圖標出每條問題落在架構的哪裡。
2. **reason set**：每條 core problem 底下，把導致它的每一條原因各列一條。每條標「已證實」（附實驗或文獻證據）或「推測」（寫要用什麼實驗或檢索去證實），並指回 F2 公式卡或 F4 介入點地圖的對應格。
3. A2 的 proposed method 逐條標明：對準哪個 core problem 的哪幾條 reason、為什麼打這幾條；本 loop 不處理的 reason 列出並寫理由。認可卡把 core problem／reason 表放在三圖之前。
4. finale 回填：每條 reason 經本 loop 實驗後是「成立／不成立／仍未知」，帶進下一 loop init。

## A2 交付（v3）
1. **Proposed method 一句話**：本 loop 改什麼。
2. **三圖（都放進認可卡）**＝三個 method 的時間序列（R131L95；Arthur 2026-11-17 07:53「三圖是 / 1:last  method(實際上的上一輪finale) / 2:本輪proposed method / 3:本輪最後實際的proposed method / 實驗設計跟實驗流程是要並排在每一個method旁的」）：① 上一輪 method（上一 loop finale 實際）② 本輪 proposed method ③ 本輪最後實際 method（A2 時尚未產生，標「待 finale」）；每個 method 旁並排它自己的實驗設計圖與實驗流程圖。method 圖＝Master「本 loop 模型架構（model.L1）」節的架構圖，改動處標出；全部照元件型錄畫，卡上附 BH 座標。每條線的 road 頁是 hot page：最上面放「理想 vs 現實」與「實驗狀況」兩張表，下面依序 ①②③ 三列，點進來就看得到理想與現實的差距和實驗進度（Arthur 同句「我要可以點進來看就知道理想跟現實差距 還有你的實驗狀況」）。
3. **為什麼可行**（必附，缺任一項不送卡）：
   - 前一 forage 階段的證據：逐條列出處（portal／原文）、原表數字與分母、作者陳述 vs 本席詮釋；並引 F2 公式卡與 F4 介入點地圖：改動填哪一格、依賴哪條公式的哪個假設（R131L95）。
   - 過去 loop 的成果：本線與相關線做過的 run、數字、失敗與教訓（附 EP id／檔案座標）。
   - 由以上推出「為什麼這樣改應該有效」，以及哪個證據最弱。
4. **風險與 break 規則**：什麼結果代表方法不成立、跳 finale。
5. **milestone_set**（必須／選擇性）。
- 認可卡標題：c<n>r1-G?｜<線> proposed method：<一句話>，你認可嗎？；選項代價照例；不設 DEFAULTABLE。
- 三張圖仍要被 Arthur 完全理解；認可的對象是 proposed method＋三張圖＋可行性論證整包。圖的畫法照 EVO-LOG／元件型錄。

## 架構圖 panel v4（Arthur 2026-11-06 11:47）
每條線每個 loop 在該線設計檔 Figma Master「本 loop 模型架構（model.L1）」節放下列圖，照元件型錄畫（OB:Assets/Libraries/arch-figure-kit），卡上附 BH 座標：
- **init 完成時，兩張**：
  1. 當前狀態：本線現在實際在跑的架構（上一 loop finale 的「實際改動」圖；第一個 loop＝原論文／原碼 Base），標上一 loop 量到的數值與所用評估器。
  2. 預計改動：本 loop 打算改成的架構，改動處粗橘框＋新增／換入／改，未動處灰底凍結，寫改動變因與控制變因；目標數值寫在旁邊（門檻與 L2 目標分開標）。
- **A2**：認可卡附三圖（見〈A2 交付〉第 2 點：① 上一輪 method ② 本輪 proposed ③ 本輪實際，各自並排實驗設計與流程）；② 的 method 圖＝init 的「預計改動」圖（A2 期間可修訂，修訂處標出）。
- **finale，一張「實際改動」**：A3 實際跑出來的架構——和「預計改動」不同處要標（實際沒做、做法改了、臨時加的），並包含：
  - 數值更新：本 loop 實測數字（附分母、EP id／UUID），寫在對應模組或輸出旁，與目標並列，標通過／未達。
  - 訓練過程面板（v4 補，Arthur 2026-11-06 WB c26r1-G1「然後以後finale圖要加上訓練時的各項數據  比如loss演變  wer演變 GPU的util與容量變化」，bh.mem 1000006581）：loss 曲線、WER／CER 曲線（逐 eval step）、GPU 使用率與顯存曲線；只推論的 loop 附推論期間 GPU 使用率與顯存；資料來源指到 EP run 原始紀錄（例：GPU-CONTEXT.jsonl）。
  - 評估器更新：本 loop 新增或換掉的評估器、參考與量法（例如新加的對齊器、計時器、第二評測器），畫進圖的評測區，並標它是新增／換入／改。
- finale 的「實際改動」圖直接成為下一 loop init 的「當前狀態」圖；三圖寫入實際結果、留在 Master 原位。
- 設計檔生命週期（11-16 調整）：圖一律在 Master 原生建立，不放截圖；代謝時完整搬到該線 design 檔；日後要用再完整搬回 Master。搬移走 bh-engine.Figma 的 `bh.figma.transfer(src_file, node, dst_file, parent, mode=move|copy)`（序列化→重建→截圖比對→move 才刪來源）；工具未落地前 Master 內既有截圖標「暫代」，工具好了逐張換成原生節點。
- 每張架構圖動手前，先讀同線既有的圖與 arch-figure-kit EVO-LOG（v4 補，Arthur 2026-11-06 WB c27r1「另外記得要先看舊有的」，bh.mem 1000006582；來源 Study-Heron 573a16348f46）。

## 仍有效
- 實驗誰都能啟動（v5；Arthur 2026-11-18 14:51）：已認可的 proposed method 範圍內，Study-Heron 與 Study-Goose 都可以直接在 EP 啟動實驗，不設 TRAIN-ADOPTION／EXECUTION-RELEASE 這類對位席放行門；啟動者登記假設並當輪告知對位席。
- 教學（Arthur 學會、面談演練）交 School-Heron 指揮，本 circuit 只交原料（R131L95，Study-Heron r728）。
- init 與 A1 界線、A3 迴圈與跳 finale 規則同 v2 建議 1–4。
- A3 每次實驗 EP 登記假設；結果與路徑當輪寫進 OB 對應論文 L1。

## 現行 loop 適用
- 四線目前在 A3（A2 已用舊作法認可）；v3 從各線下一個 loop 的 A2 開始用。v4 的 panel 規範從各線本 loop 的 finale 開始用：Speech A、Speech B（r673 已進 finale）補「實際改動」圖；Graph A、Graph B 到 finale 時照做。
- 第一個預計套用：SpeechB 下一 loop（候選 E-SB2：會議開頭 enrollment 暖機 Sortformer AOSC；forage＝JEDIS-LLM SPC Table 3 profile、Streaming-Sortformer；過去 loop＝E-SB1 結果，待跑完）。
