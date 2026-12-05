# Portfolio

[![ci](https://github.com/arthur0824hao/Portfolio/actions/workflows/ci.yml/badge.svg)](https://github.com/arthur0824hao/Portfolio/actions/workflows/ci.yml)

郝東彥（Arthur，arthur0824hao）的作品集。

| 專案 | 內容 | 位置 |
|---|---|---|
| BH（Become Human） | 跨主機多代理協作系統：13 個子系統的說明、[方法論](./bh/methodology/README.md)、每天自動同步的[現況與規則節錄](./bh/live/STATS.md)，以及 6 支可離線執行的示範 | [bh/](./bh/README.md) |
| PLLTmap | 為佩洛勒迪工作室製作的架空世界互動地圖，收錄 392 筆地理節點與索引資料，以 GitHub Pages 公開部署 | [plltmap/](./plltmap/README.md)（線上版：<https://arthur0824hao.github.io/PLLTmap/>） |
| CallOfTheGoose | 跑團用的 Discord 機器人：擲骰（含 CoC 檢定語法）、先攻追蹤、角色資料、語音頻道播放音樂；附 292 項自動測試 | [callofthegoose/](./callofthegoose/README.md) |
| GreF-GNN | 圖神經網路詐騙偵測研究（Tung-Yen Hao, Yin-Ju Wu, Bi-Cheng Yan, Tien-Hong Lo, Berlin Chen） | APSIPA ASC 2026 口頭發表（論文集待出版） |

## 這個庫怎麼維護

- 每個資料夾都是從私人開發庫抽出的乾淨版本：只放公開用的檔案，不帶開發歷史、金鑰、設定、日誌與私人資料。
- `bh/live/` 由 BH 主機每天執行 `tools/bh_sync.sh` 自動更新：重算統計、節錄公開條文，掃描通過才推送。
- 每次推送都由 CI 檢查：掃描金鑰與私人路徑（`tools/sanitize_check.py`）、重跑 CallOfTheGoose 的測試、確認 PLLTmap 線上版打得開。
