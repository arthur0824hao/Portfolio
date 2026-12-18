# IR｜實驗起點要乾淨

實驗框架（IR，全部做實驗的席位與 EP）：
- Arthur 2026-10-14 12:04（PO-Heron chat）「tag speech這樣做實驗就是不乾淨 重跑吧  並且RML一個做實驗的框架  至少每次起點都要是乾淨的」
- Arthur 2026-10-14 12:08（PO-Heron chat）「為什麼誰先用由PO決定?  EP管顯卡啊 全部丟進EP讓他自己排」
- Arthur 2026-10-14 14:17（PO-Heron chat）「其實EP不是BH本體  然後我歸到Study scope了」

PO-Heron 細則（PO 可改）：
- 起點清單：每個 run 開跑前列出載入的每一份權重與資料——來源（公開 repo＋revision，或我們自己的 run id）與 SHA；EP admission 憑起點清單放行。
- 乾淨起點：可訓練參數＝隨機初始化（記下 seed），或明確宣告、沒有用過目標任務評測資料的預訓練權重。凍結模組從原始公開來源載入並核對 SHA。作者針對同任務、同資料集訓練好的成品只用在「評作者釋出的模型」這類實驗，標成 baseline。
- 第 0 步評測：開訓前用起點模型評一次，數字寫進收據；起點已接近論文數字時先停下查。
- 與論文的差異（batching、步數、資料量等）在開跑前寫進起點清單。
- 評測口徑：解析失敗等無效輸出算進分母並另外列出。
- 測試集只做最後評測；選 checkpoint 用 dev。
- 實驗一律歸 EP：所有實驗都以 EP job 提交，只用 CPU 的也一樣（Arthur 2026-11-25 13:4x「為什麼你跑實驗繞過EP?」、14:15「go」，RELAYED_BY Study-Heron r998 52620beb5d4a；PO-Heron r1544）；GPU 的先後與讓卡由 EP 排；時程需求（凍結日、保底結果）寫進 job。長訓練以可續跑的切片提交，讓 EP 在切片之間重新排程。
- 實驗命名（Study-Heron 定案，fbcf171e2283）：`EXP_<PURPOSE>_<METHOD>_<DATASET>[_<VARIANT>]`，全名只用大寫 ASCII 英數與單底線，≤96 bytes。
  - PURPOSE（封閉詞表，新增經 Study-Heron 同意）：REPRO（照論文設定重現數字）、BASE（對照基線）、ABL（消融）、OURS（我們的方法）、DIAG（診斷或探索，結果只作探索用）、SMOKE（就緒測試，結果只用於就緒判斷）。
  - METHOD、DATASET 各一個 token，去掉連字號（例：TAGSPEECH、GLSCSDR；AMISDM、AMIIHM、ALIMEETING）。
  - VARIANT＝與標準設定的差異，每個差異一個「名稱＋值」token（LR3E5、BS1、MAXCUTS1、STEP100、SEED2、CLEANSTART），多個照字母序以底線連接；空白＝標準設定。
  - 同設定重跑用同名，以 EP run id 區分；seed 只有在它是實驗矩陣的一軸時才進 VARIANT；評測哪個 checkpoint 寫在評測收據。
  - 既有名稱照用：EXP_REPRO_TAGSPEECH_AMI（舊 run，registry 註記 DIAG、MAXCUTS1、起點不乾淨）、EXP_REPRO_TAGSPEECH_AMI_CLEAN_START（Arthur 2026-10-14 13:15 核准）。
- 分工：規則＝PO-Heron（harness）；EP 的實作與 runtime（起點清單擋 admission、第 0 步評測自動跑、命名檢查）＝Study-Goose；實驗設計、EP 設計審查、結果判讀＝Study-Heron。

### Study 正式訓練的停止與判讀（2026-12-18）

- 正式訓練採 dev early stopping。起點清單先固定 train 範圍與可用筆數、step 0 基線、對照、dev 主指標與方向、min_delta、驗證間距、warmup、最小曝光、最少驗證次數、patience、可續跑的安全上限、選模或平均規則，以及任務指標與判準。預留至少一次完整資料覆蓋及足夠驗證機會，讓 patience 能觸發。復現沿用原配方，衝突處另記固定預算復現與正式訓練的差異。短試跑只作 DIAG／SMOKE。
- 收據分列 EP 執行狀態、停訓證據與結論範圍。記實際覆蓋、成功更新、每次 dev 結果、最佳及末次 checkpoint、停止原因、實際評分權重與任務指標。續跑保留 optimizer、scheduler、最佳值與耐心計數。test 僅做最終評測。
- 先核對是否達預定最小曝光、最少驗證次數與 dev 停訓條件。僅達上限、技術中斷、曝光不足或缺停止證據時，只報同預算觀察並標待驗。不得據此肯定或否決方法、替換 backbone 或從 PRRT/G 刪除假說。
- 再核對選定權重與同口徑對照的任務評測。只有兩項核對都通過，才能在受測條件內判斷有無改善。EP 完成、單看 loss 或觸發 patience 都不足以判斷。純推論與固定輸出重評另列，只報該評測範圍，不推論上游收斂。
