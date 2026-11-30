# CallOfTheGoose

跑團（TRPG）用的 Discord 機器人，原本是給自己和朋友開團用的。

## 功能

- **擲骰**：一般骰式與 Call of Cthulhu 檢定語法（例如 `cc 49`），常用骰式可以存起來一鍵擲。
- **先攻追蹤**：戰鬥時記錄每個角色的先攻順序與回合。
- **角色資料**：存放與查詢角色資料。
- **音樂**：在語音頻道播放團務用的背景音樂，以歌單管理。

## 架構

| 位置 | 內容 |
|---|---|
| `bot.py` | 進入點：讀環境變數、載入指令模組、啟動機器人 |
| `cogs/` | 指令：擲骰（dice）、一般（general）、先攻（initiative）、音樂（music） |
| `ui/` | Discord 按鈕與面板 |
| `utils/` | 骰式解析、先攻、角色存取、資料庫、指令使用者檢查、音樂 |
| `tests/` | 292 項自動測試（pytest） |

設計說明見 [ARCHITECTURE_UNIFIED.md](./ARCHITECTURE_UNIFIED.md)。

## 在自己的電腦跑

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m pytest            # 測試不需要 Discord 或資料庫
```

要真的上線需要自備：環境變數 `DISCORD_BOT_TOKEN`（Discord 機器人金鑰）、`DATABASE_URL`（PostgreSQL），以及播放音樂用的 ffmpeg。

## 關於這個公開版

這是從私人開發庫抽出的乾淨版本：只含程式碼、測試與說明，不含開發歷史、金鑰、設定檔、日誌與音樂檔。`utils/setup_postgres.py` 裡的資料庫密碼以 `<REDACTED>` 代替。
