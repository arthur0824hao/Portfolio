# IR｜共用實驗機只在自己的 home 讀寫

共用實驗機（IR-shared-host-home-only）：node-c、node-b cluster（含 node-x、node-x）與他人共用；一切讀寫、暫存、安裝、刪除只在 ~/（node-c /datas/node-x/arthur0824hao/、node-b /share/node-x/arthur0824hao/）；暫存寫 ~/.cache；遠端破壞性動作寫成單一 script，開頭確認 hostname 與每條路徑的 home 前綴；刪除與保存同一 script，保存驗證成功後才刪；主機層級（root、系統 cron、系統服務）交 Arthur。
