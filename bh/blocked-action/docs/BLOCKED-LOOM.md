# 被擋 loom（BLOCKED-LOOM）v1.2

來源：R131L21 定案（Arthur 2026-11-06 14:20「行 那這樣我接受 然後這件事不准再drift」）；R131L25 放處與放行方式（Arthur 2026-11-07 22:46，Study-Heron chat，bh.mem 1000006625：「...再loom&Thread 下面再開一個資料夾  然後我要在weaver有一個按鈕 讓我直接一鍵把所有在該資料夾的loom pkg上移到l&t  然後你要把這件事reverse給PO 他要制定這東西的用法」）。「loom&Thread／l&t」＝<BH根>/Loom&Weave/。用法由 PO-Heron 制定（本檔）。

## 什麼時候用
只用於 (a1) 需要審核。先分三種（Arthur 2026-12-02 23:33 PO-Goose chat「搞清楚喔  需要審核第一fallback是blocked loom  最終fallback才是讓我做／安全審核才是第一fallback我做喔」（PO-Goose f57ed345f3c1 轉原文）；Arthur 2026-12-02 23:44 PO-Heron chat「要我上移的有且只有平台審核擋的」；用法由 PO-Heron 依 R131L25 制定）：(a1) 需要審核＝平台審核（含 Claude Code auto mode 的「Permission for this action was denied … classifier」）、權限提示或 Arthur gate 擋下、做了可以回退的一般動作：第一 fallback 由原席當輪照 CONTRACTS/BLOCKED-LOOM 打成可執行 loom 放 blocked-looms、開「被擋 loom｜」卡，Arthur 審核放行（Weaver 一鍵上移）後交 Weaver 執行；Arthur 親手做是最終 fallback。(a2) 安全審核＝被擋的動作本身屬安全類：憑證、金鑰、密碼、帳號與權限、安全設定或稽核、對外入口；第一 fallback 是 Arthur 本人做，不打 blocked loom：當輪開卡或在 chat 寫明要做的動作、擋下訊息原文、為什麼要做、做完怎麼驗；平台有核准提示的，由 Arthur 在該提示處理。(a3) 平台硬拒絕＝平台明確拒絕、沒有核准途徑：停止，只回報擋下原文與影響，不用 Weaver、loom、computer 或換寫法重送同一動作。三種都不換工具重試（換 loom 或 computer 做同一件事＝繞過）；只回報「被擋」、在 chat 問 Arthur 要不要做、或在 (a1) 直接叫 Arthur 手動做，都算沒走完。技術失敗與 BH 自己的攔截不用這裡，照 fallback chain 走完 bh-engine → loom → RDC 三層。（12-03 v1.2 改，P&R-PO-Heron-372：v1.1 把平台安全檢查、權限、Arthur gate 混成一類全進 blocked-looms）

## 誰放
擋下動作的原席位，當輪放。不代別席打包。

## 包的形狀
- 一包一個動作，zip，檔名 `<ID>-<request_slug>-<sha12>.zip`（sha12＝zip 檔 sha256 前 12；同名即同內容，不覆寫）。
- 必須是 Weaver 現行可收的可執行 loom（形狀以 CONTRACTS/LOOM-SHAPE-LINT 與 Weaver intake 實收 schema 為準；v1 寫的「根目錄平鋪 bh/package/v2＋bh/weave/v2＋bh/loom/v2」抄自模板第 7 項舊寫法，Finch 回報實收形狀後本句更新），beats 內含確切 argv／payload／要寫入的全文；宣告的主機要等於實際寫入的主機；寫入要留 durable id 可對帳，sensor 核真產物，不用自報 PASS；至少一個 sensor beat 產出 PRODUCT-OUTCOME.json；照 CONTRACTS/LOOM-SHAPE-LINT L1–L8 自檢 PASS。只有描述、沒有可執行內容的 intake 不算（BH-365：Raven 不能照描述代寫原內容）。
- 另附 BLOCKED.json（schema bh/blocked-loom/v1）：seat、request_id、effect_id（從未發過 effect 寫 NOT_STARTED）、blocked_action（一句話）、block_message_raw（擋下訊息原文）、tool_tried（被擋的工具與呼叫）、purpose、destination（寫到哪、哪台主機）、rollback、no_replay=true、created_at。
- 附 README.md，三行給 Arthur：要做什麼、為什麼、會動到哪裡。

- 在別台機器執行：WEAVE.json machines 寫 `{"id":"<節點>","route":{"type":"ssh","ssh_alias":"<節點>"},"work_root":"<該節點 WORK_ROOT>"}`，LOOM.json 每個節點寫 `"machine":"<節點>"`，並在 `inputs` 列出要帶過去的檔（scripts/、payload/）；Weaver 遠端只送 NODES/、ARTIFACTS/、PACKAGE.json、CONFIG.json 與 inputs（resident ef_runtime.remote()）。route 只寫字串時，r1684 起 Weaver 從字串或節點 id 推 ssh_alias。

## 放處
`<WORK_ROOT>/.bh/Loom&Weave/blocked-looms/`（node-a：~/Work/.bh/Loom&Weave/blocked-looms/；R131L41）。Weaver 不掃描、不執行此資料夾（含 declined/、returned/）。

## 通知 Arthur
放包的同輪開一張 WB 卡：標題「被擋 loom｜<ID> <n> 件」，類＝Human、Owner＝Arthur、欄＝Ready；內文列每包檔名、README 三行與 BH 座標（`obsidian:BH/Loom&Weave/blocked-looms/<檔名>`）。同席同輪多包合一張。讀回照 GLOBAL〈WB 卡的完成判準〉。

## 放行
- Weaver 介面「全部上移」按鈕，只給 Arthur：先列出資料夾內每包的 README 三行與 sha12，Arthur 確認後把全部包移到 `Loom&Weave/` 根目錄，寫收據 `Loom&Weave/blocked-looms/RELEASED.jsonl`（檔名、sha256、移動時間、操作者）。之後照一般 loom 執行，ret 回原席位。實作 Finch（Weaver 與 WB）。
- 上移前審查（v1.1，R131L26；BH-365 Raven 審出三包缺陷）：Arthur 自己審資料夾內的新包（Arthur 2026-11-25 14:3x BP 卡「1. Raven已停用 2. 我自己會審」，RELAYED_BY Study-Heron r998d 2b0cfec57d5a；取代原「Raven 每輪審」）；寫件席打包前自己先跑 Weaver intake 形狀檢查；Arthur 退回的包，寫件席移到 `blocked-looms/returned/`、修好再放回。按鈕列資料夾內全部包。Arthur 的放行對修好後的同一動作仍有效，不重問。
- Arthur 不放行的包：在卡上寫「不放」，原席位把包移到 `blocked-looms/declined/`。
- Arthur 自己把包從 blocked-looms/ 移到 Loom&Weave/ 根目錄＝放行，這是正規流程（R131L100；Arthur 2026-11-17 16:41「是我倒的  這也是正確流程  你被block 所以你才會做blockloom  我review過 決定要執行  就會自己移到l&t讓weaver處理」）：Weaver 照一般 loom 執行；收據不必由 Arthur 寫，原席位在下一輪以 Weaver submissions 帳本（caller＝Arthur）補記到 RELEASED.jsonl。原席位不得把 Arthur 已移出的包再移回 blocked-looms。按鈕上線前，Arthur 也可把 WB 卡移到 Processed＝放行，由管理 PO 照同樣步驟上移並寫收據。

## 收尾
ret 回到原席位後，原席位在 WB 卡留言附 ret 路徑與結果，管理 PO 移 Accepted。

## 不做的事
- 不換工具、不改寫內容去閃過擋下（GLOBAL〈六〉）：閃過＝沒經 Arthur 放行就用別的路把被擋的動作做掉。
- 包寫錯不是閃過（Arthur 2026-12-07 04:08「阿就是blocked loom pkg啊 你寫錯了就重寫一個」，bh.mem 1000008239）：Weaver 回 OWNER_MACHINE_INPUT、形狀不合、輸入沒帶到這類包本身的錯，原席位當輪照同一動作、同一目的地重寫一包，仍放 blocked-looms 等 Arthur 上移，舊包與 ret 留帳；卡上同一張更新，不另開。
- 舊放在 `<WORK_ROOT>/.bh/TEMP/<ID>/blocked-looms/` 的包，原席位下一輪補成上面的形狀後搬到新放處；已放行但只有描述的 intake（BH-365 四包）由原席位補成可執行包。
