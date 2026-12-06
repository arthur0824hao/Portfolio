# proposed.*｜通用規格（任何 domain、任何席位）

來源：
- Arthur 2026-11-19 11:31（PO-Heron chat）「錯 正確是你把study專用的代謝出來 變成通用版 再bp回去讓study引用」：本檔＝從 CONTRACTS/CIRCUIT-ARTHUR-RESEARCH.md（v5 A1／A2／panel v4）抽出的通用版；研究 circuit 改為引用本檔，只保留研究專屬的部分。
- Arthur 2026-11-19 09:02（WB，給 Study-Heron）「我要你做的是proposed Master(就原定義 但名字換成Master) 也就是完整的一套proposed set／proposed flow」；09:44（WB）「包括所有proposed.** (除了master本身)」「proposed.flow要是流程的 .method就照之前定義 .architecture要是架構圖」；10:21（WB）「study circuit中一樣是proposed.method 只是有時候我要真的完完整整的了解 就會特別提出我要proposed.master」。
- Arthur 2026-11-18 16:03（GLOBAL R131L105 同條）：先交 core problem set 與 reason set，再提 proposed method。
- Arthur 2026-11-19 BH-607「其他」欄（IR design-figma R131L108）：L0 草圖用 Obsidian Excalidraw，認可後的完整 proposed method 升 L1 Figma。

## 1 什麼時候用哪一個
- 預設單位是 **proposed.method**：任何 circuit、任何要 Arthur 認可的改動，都交 proposed.method。
- **proposed.master** 只在 Arthur 明講「我要 proposed.master」時才做；master＝下列全部 proposed.* 組件放在同一份文件（master 本身不再巢狀）。
- 名稱：proposed.method 不改名為 master；研究流程、系統修法、產品提案都一樣。

## 2 組件（proposed.master 全部要有；proposed.method 至少要有 ★ 的）
| 組件 | 內容 | 必備 |
|---|---|---|
| 熱頁 | 最上面兩張表：「理想 vs 現實」（每個指標的目標、現況實測、差距）與「驗證狀況」（每次實驗、演練或試跑的時間、狀態、結果座標） | ★ |
| proposed.core_problem_set（＝RQ_set） | 當前有哪些問題，可多條；每條一句具體表述：現象、發生在哪個模組或環節、量到的數字與分母、證據座標。不寫「效果不好」這種話 | ★ |
| proposed.reason_set | 每條 core problem 底下，導致它的每一條原因各一條；標「已證實」（附證據座標）或「推測」（寫用什麼實驗、讀回或檢索去證實） | ★ |
| proposed.method | 一句話方法；模組表（每個模組逐條標對準哪些 reason、負責席位、子卡）；本輪不處理的 reason 列出並寫理由 | ★ |
| method 三圖 | 三個 method 的時間序列：① 上一輪 method（上一輪實際） ② 本輪 proposed ③ 本輪最後實際（提案時標「待 finale」）；每個 method 旁並排它自己的**驗證設計**（每列只動一個新變因，以橘框標；下方列控制變因、目標與門檻、break）與**驗證流程** | ★ |
| proposed.architecture | 架構圖兩張：當前狀態（標實測數字）、預計改動（改動處粗橘框＋「新增／換入／改」，未動處灰底「凍結」；寫改動變因與控制變因；目標數值寫在旁邊，門檻與目標分開標）。core problem 的落點標在當前狀態圖上 | ★ |
| proposed.flow | 流程圖：從開工到判定的步驟，閘用菱形，沒過的回頭路畫出來 | master |
| 為什麼可行 | 先前證據（forage、文獻、外部做法，附出處與數字）；過去輪次的成果與失敗（附座標）；由此推出為什麼這樣改應該有效；**哪個證據最弱** | ★ |
| 風險與 break | 什麼結果代表方法不成立、停下跳 finale | ★ |
| milestone_set | 必須／選擇性，每個附讀回方式 | ★ |
| proposed.validation | 先後與驗收 | master |
| proposed.decision | Arthur 已決定的（附原話）與待決定的 | master |
| proposed.evidence | 證據座標總表 | master |

## 3 圖的做法
- 層級照 IR design-figma〈設計層級〉：提案階段是 L0，用 Obsidian Excalidraw；圖由 Obsidian CLI 經 Excalidraw 外掛建立，文件裡用 `![[圖.excalidraw#^frame=<id>|寬]]` 嵌入；交付前用 `obsidian dev:screenshot` 讀回實際畫面。Arthur 認可後升 L1 Figma。
- 圖式文法：OB:Assets/Libraries/arch-figure-kit（形狀、線、顏色有意義；正交走線；改動粗橘框；凍結灰底；數字沒驗證標「L0 待核」）。動手前讀同主題既有的圖與 EVO-LOG。
- 一個提案一張圖檔，每個組件一個 frame。

## 4 認可與收尾
- 認可入口：Ready 卡（GLOBAL〈看板卡片動線〉）。卡上放一句話方法、文件與圖的 BH 座標、選項；論證正文在文件裡。
- 位置（R131L116）：Proposed 文件與圖放所屬庫的 human/Proposed/<owner 席位>/（BH 本體的放 OB:BH/human/Proposed/）；Study、Portal、School 等 domain 的提案放各自 domain。卡上寫這個 BH 座標。
- 收尾（finale）：畫 ③ 本輪實際；回填每條 reason 經本輪驗證後是「成立／不成立／仍未知」，帶進下一輪的 core problem set。

## 5 各 circuit 的專屬部分
- 研究（arthur_research）：CONTRACTS/CIRCUIT-ARTHUR-RESEARCH.md——forage F1–F5、model.L1 架構節、訓練過程面板、EP 登記、A1／A2 的 agenda 位置。
- 其他 circuit：commander 在自己的 circuit 契約寫專屬部分，通用部分引用本檔。
