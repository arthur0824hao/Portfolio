# burrow（深挖：遞迴 DFS forage）v1

來源：Arthur 2026-11-10 10:58（Bangkok，Study-Heron chat）「Btw 我要一個新協議 Recursive dfs的forage 比如你forage到一個項目 你要繼續往他連結的東西追下去 給我一個名字」；名字 burrow 由 Study-Heron 提（e11ec4e70777），Arthur 把後奏卡 BH-398 移 Processed＝採用；PO-Heron 制定（R131L31）。

## 和 forage 的差別
- forage：在一層內廣找來源，找到的項目不再往下追。
- burrow：從一個起點，深度優先往它連到的東西一路追下去。

## 指令
`acp burrow <起點>`（起點＝論文、model card、repo、資料集、網頁之一）。

## 做法
1. 每個節點讀完，抽出它連到的東西：論文的引用與被比較的方法、model card 的資料集與基底模型、repo 的依賴、資料集的來源與授權。
2. 先往第一個相關的子節點一路追到底，再回頭追下一個（DFS）。
3. 停止條件：深度上限（預設 3）、節點總數上限（預設 40）、已訪問集合去重（arXiv ID／DOI／正規化 URL）、遇到環就停；與題目無關的子節點剪掉並寫剪枝理由。上限可在指令後覆寫（例：`acp burrow <起點> depth=4 nodes=60`）。
4. 沿用 forage 規則（GLOBAL〈分工〉研究條）：只讀、有界讀取、不下載、不開帳號、不接受條款；一手來源優先；每筆附連結與觀察時間；作者陳述與詮釋分開。

## 產出
- 一棵樹：父→子邊；每節點一行：是什麼、為什麼相關、來源錨點、信心（觀察／推導／推論）。
- 未展開的前沿清單：下一輪可從前沿續挖（`acp burrow --resume <樹檔>`）。
- 放處：發起席的 <WORK_ROOT>/.bh/TEMP/<ID>/burrow/<日期>-<起點slug>/（TREE.md＋TREE.json）；要給 Arthur 看的，摘要進對應 L 層文件並附 BH 座標。

## 驗收
一次實際 burrow 的產出含樹、前沿清單與每節點來源錨點。
