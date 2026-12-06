# IR｜Figma 設計流程

Figma 設計流程（IR，全部做設計的席位）：
- Arthur 2026-10-14 03:36（TRPG-Heron chat，TRPG-Heron 641cae1f22f2 轉）「你在代謝完後 開一個新page 我approve之後你再做下一個page並代謝前一個 以後design都這樣 要reverse給PO」
- Arthur 2026-10-14 11:38（同時對 TRPG-Heron 與 PO-Heron）「另外以後每個fRAME都要有一個annotation  只要裡面有未解的annotation  就是待批准  然後代謝都COD的代謝進annotation.Frame 最後全Frame過了 就正規進Master跟元件    btw figma.assets建立一下」
- Arthur 2026-10-14 03:19 TRPG-Heron grill g5 留空，照 arthur.return「以WB回復優先 其次採用建議」採推薦：每個 release 同輪把改到的元件同步到 Figma 00 · Master，並對照元件 spec 清單。

PO-Heron 細則（PO 可改）：
- 設計層級：L0 草圖用 Obsidian Excalidraw，L1 正式設計用 Figma（R131L108；Arthur 2026-11-19 BH-607「其他」欄「行吧 那就照幾個月前的定位  L0就是Obsidian 偏草圖 應用的話我覺得舉例是study circuit 的想法階段可以用這個(應該比figma好畫省token?)然後認可agenda的完整proposed method再變成L1 Design and so on 如何?」；PO-Heron 同意，bh.mem 1000007512）：circuit 的想法 agenda、proposed 草圖、審閱標註用 Obsidian Excalidraw；圖由 Obsidian CLI 經 Excalidraw 外掛建立，再嵌入文件（`![[圖.excalidraw#^frame=<id>|寬]]`），不在文件裡內嵌圖的原始資料；交付前用 `obsidian dev:screenshot` 讀回實際畫面。認可 agenda 的完整 proposed method、產品介面、release 同步用 Figma。L0 升 L1：frame 匯出 SVG，經 bh-figma-transfer 匯成 Figma 向量，再照 arch-figure-kit 元件型錄重組。Markdown 文字的標註用 Obsidian 的 ==螢光== 與 %%註解%%（Arthur 2026-11-19 10:26「文字標註已有==== %%%%」）；Excalidraw 圖上的標註用紅色便利貼、席位用藍色回覆。
- 一次一個設計 page：新設計開新 page；Arthur approve 後才開下一個，同時把前一個 page 的畫面併入 00 · Master、元件併入元件頁，再刪掉那一頁。側邊欄的 page 依用途分組，讓人一眼看懂（R131L93；Arthur 2026-11-16 23:23（PO-Heron chat，附蘇格拉底教室側邊欄截圖）「btw figma的側邊欄可以這樣分組 也可以用-----<xxx>----這樣標示清楚 這件事請diffuse出去 對human友善」）：組與組之間放一個只當分隔線、內容留空的 page，名稱寫成 `----------(組名)----------`；常用的組是主流程（產品各端、各模式的畫面，放最上面）→ `(共用區)`（元件庫、共用畫面、載入畫面）→ `(設計稿)`（正在等 Arthur approve 的設計 page）→ `(封存)`；封存的 page 名稱前加 `[封存]`，Master 與 assets page 依內容放進對應組。整理現有檔案時只移動 page 順序、加分隔 page，不改畫面內容。
- frame 註記：設計 page 上每個 frame 有一則 frame 層級的註記；frame 內還有未處理的註記＝待批准；處理完的註記依 COD 併進那一則 frame 註記；page 上全部 frame 通過才併入 Master 與元件。annotation 生命週期與終態照 GLOBAL「Figma annotation 生命週期」。
- release 同步：每次發版，同一輪把改到的元件同步到 00 · Master，對照元件 spec 清單（每條附 Arthur 原話與一條產品測試）；Figma 與上線版本不一致時，以 Figma 為準修程式，或回 Figma 改稿請 Arthur approve。
- assets：每個設計檔有一個 assets page（例：Figma:Shinobi.Shinobi.assets · 圖像素材），放圖像素材的來源元件，旁邊列對應的 repo 檔名。
- Figma 位置照 GLOBAL「Figma 座標」寫。
- Dev Mode（Arthur 2026-10-14 12:27（TRPG-Heron chat）「btw我發現有dev mode  你有看到我標的readytodev嗎?」；TRPG-Heron c036839e3143 讀法）：Arthur 在 Dev Mode 標 Ready for dev＝那個 node 可以照圖實作；上線後實作席在該 node 的 frame 註記寫 approve&&keep 與上線版本，並把 dev 狀態改成 Completed（bh-engine.Figma 能寫 dev 狀態之前，請 Arthur 手動改）。
