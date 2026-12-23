# Discord 音樂機器人 - Mujica

[English](./README.md) | 中文版

一個功能豐富的 Discord 音樂機器人，使用 discord.py 構建，透過 yt-dlp 支援多種影音平台播放、智能推薦和完整的播放列表管理。

## ✨ 功能特色

### 🎵 核心音樂功能
- **多平台支援**：透過 yt-dlp 支援播放多種影音平台上的單曲或完整播放列表
- **佇列管理**：智慧型佇列系統，在播放器中視覺化顯示
- **多種循環模式**：
  - 無循環：依序播放歌曲
  - 單曲循環：重複播放當前歌曲
  - 佇列循環：重複播放整個佇列
  - 隨機播放：隨機選擇歌曲
  - 推薦模式：根據當前歌曲自動播放推薦歌曲
- **音量控制**：可調整音量，每個伺服器獨立設定
- **即時進度**：即時進度條，每 10 秒自動更新

### 🤖 智能功能
- **智能推薦**：基於 YouTube API 的歌曲推薦，具備重複檢測功能
- **自動斷線**：閒置 5 分鐘後自動離開頻道
- **播放列表支援**：伺服器管理員可啟用/停用播放列表功能
- **播放歷史**：追蹤並顯示使用者和伺服器的聆聽記錄

### 🎮 互動式控制
- **按鈕式播放器**：直覺的控制介面，包含：
  - 播放/暫停切換
  - 跳過至下一首
  - 音量調整
  - 循環模式切換
- **進度顯示**：顯示當前位置、總時長和視覺化進度條
- **佇列預覽**：直接在播放器嵌入中顯示待播歌曲

### 📊 歷史記錄與統計
- **使用者歷史**：查看個人聆聽記錄和播放次數
- **伺服器歷史**：全伺服器的播放統計
- **SQLite 資料庫**：歌曲和播放記錄的持久化儲存

## 📋 系統需求

- Python 3.8 或更高版本
- 系統需安裝 FFmpeg
- 系統需安裝 Node.js 20+ 並加入 PATH（選用，但建議安裝，詳見下方說明）
- Discord Bot Token
- YouTube Data API v3 金鑰（選用，用於推薦功能）

## 🚀 安裝步驟

1. **克隆專案**
```bash
git clone https://github.com/yourusername/BillCipherrr-DC_bot_mujica.git
cd BillCipherrr-DC_bot_mujica
```

2. **安裝依賴套件**
```bash
pip install -r requirements.txt
```

3. **安裝 FFmpeg**
   - **Ubuntu/Debian**：`sudo apt-get install ffmpeg`
   - **macOS**：`brew install ffmpeg`
   - **Windows**：從 [ffmpeg.org](https://ffmpeg.org/download.html) 下載

4. **安裝 Node.js（建議安裝）**

   yt-dlp 會用 Node.js 作為 JavaScript runtime 來解密 YouTube 的簽章，才能使用較不容易被擋的 `web`/`web safari` client。沒有 Node.js 的話，yt-dlp 會靜默退回 JS-less 的 `android_vr` client，串流網址較容易遇到 403 錯誤。
   - **Windows**：`winget install --id OpenJS.NodeJS.LTS -e`（安裝後請**開一個新的終端機視窗**，PATH 更新才會生效）
   - **Ubuntu/Debian**：`sudo apt-get install nodejs`，或透過 [nvm](https://github.com/nvm-sh/nvm) 安裝
   - **macOS**：`brew install node`

   安裝後用 `node --version` 確認版本 >= 20。如果 bot 啟動時印出「警告：找不到 node 執行檔」，代表執行 bot 的那個終端機/程序的 PATH 裡沒有 node。

5. **設定環境變數**

在專案根目錄建立 `.env` 檔案：
```env
DISCORD_TOKEN=你的Discord機器人Token
YOUTUBE_API_KEY=你的YouTube_API金鑰
# 以下為選填
GEMINI_API_KEY=問答遊戲使用的Gemini_API金鑰（必須是付費層，免費層會用內容改進Google產品）
QUIZ_MODEL=問答遊戲使用的模型（預設 gemini-3.8-flash）
QUIZ_MONTHLY_BUDGET_USD=問答遊戲每月花費上限，美元（預設 8）
ALERT_WEBHOOK_URL=接收異常通知的Discord_webhook網址
BACKUP_DIR=資料庫備份資料夾（預設 ./backups，建議放在另一顆硬碟）
```

6. **啟動機器人**
```bash
python bot.py
```

## 🖥️ 使用 systemd 設定開機自動啟動（Linux）

在 Linux 伺服器上，可以讓機器人開機時自動啟動、在指定的 conda 環境（例如 `DC_bot`）中執行、程式當掉時立刻自動重啟，並且每 10 分鐘由一個 watchdog 檢查一次，若發現沒在執行就自動啟動。這裡使用兩個 systemd service 加一個 timer 來達成，不需要 cron，也不需要長期開放 passwordless sudo。

**1. 主服務** — `/etc/systemd/system/dc-bot-mujica.service`
```ini
[Unit]
Description=DC_bot Mujica Discord Music Bot
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
Type=simple
User=<你的Linux使用者名稱>
Group=<你的Linux使用者名稱>
WorkingDirectory=/path/to/BillCipherrr-DC_bot_mujica
Environment="PATH=/path/to/conda/envs/DC_bot/bin:/path/to/node/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/path/to/conda/envs/DC_bot/bin/python bot.py
Restart=always
RestartSec=10
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```
`ExecStart` 直接指向 `DC_bot` conda 環境裡的 `python` 執行檔，所以機器人一定會在該環境底下執行，不需要依賴啟動它的 shell 是否有先 `conda activate`。`Restart=always` 讓程式當掉後大約 10 秒內就會自動重啟。

**2. Watchdog 服務** — `/etc/systemd/system/dc-bot-mujica-watchdog.service`
```ini
[Unit]
Description=Ensure dc-bot-mujica.service is running (watchdog)

[Service]
Type=oneshot
ExecStart=/bin/bash -c 'systemctl is-active --quiet dc-bot-mujica.service || (systemctl reset-failed dc-bot-mujica.service; systemctl start dc-bot-mujica.service)'
```

**3. Watchdog timer** — `/etc/systemd/system/dc-bot-mujica-watchdog.timer`
```ini
[Unit]
Description=Run dc-bot-mujica watchdog every 10 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=10min
Unit=dc-bot-mujica-watchdog.service

[Install]
WantedBy=timers.target
```
每 10 分鐘檢查一次主服務是否在執行，若沒有就重設失敗狀態並重新啟動——這是 `Restart=always` 之外的保險機制（例如服務被手動停掉，或觸發了 crash-loop 的啟動次數限制時）。

**安裝（需要 sudo，只需執行一次）：**
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dc-bot-mujica.service
sudo systemctl enable --now dc-bot-mujica-watchdog.timer
```

**檢查狀態／查看日誌：**
```bash
systemctl status dc-bot-mujica.service
journalctl -u dc-bot-mujica.service -f
systemctl list-timers dc-bot-mujica-watchdog.timer
```

**復原／解除安裝：**
```bash
sudo systemctl disable --now dc-bot-mujica.service
sudo systemctl disable --now dc-bot-mujica-watchdog.timer
sudo rm /etc/systemd/system/dc-bot-mujica.service
sudo rm /etc/systemd/system/dc-bot-mujica-watchdog.service
sudo rm /etc/systemd/system/dc-bot-mujica-watchdog.timer
sudo systemctl daemon-reload
sudo systemctl reset-failed
```
這會停止兩個服務、取消開機自動啟動、刪除 unit 檔案，並清除 systemd 中殘留的狀態——之後機器人就會回到需要手動執行 `python bot.py` 才能啟動的狀態。

## 🎯 指令說明

### 音樂指令
- `/play <url>` - 播放支援平台上的歌曲或播放列表
- `/leave` - 讓機器人離開頻道並清空佇列
- `/sites` - 查看本機器人支援的影音平台

### 播放器控制（按鈕介面）
- **⏸️ 暫停** - 暫停/繼續播放
- **⏭️ 跳過** - 跳到下一首歌
- **🔁 單曲循環** - 切換單曲重複播放
- **🔁 佇列循環** - 切換佇列重複播放
- **🔀 隨機播放** - 切換隨機播放模式
- **🎲 推薦模式** - 切換自動推薦模式
- **🔊 音量** - 調整播放音量

### 歷史記錄指令
- `/history user [使用者]` - 查看使用者在此伺服器的聆聽記錄
- `/history server` - 查看伺服器的聆聽記錄

### 問答遊戲指令
由 Google Gemini 根據頻道的歷史對話出四選一的題目，公布答案時附上來源訊息連結。頻道裡至少要有 30 則可用的訊息，機器人需要「讀取訊息歷史」權限。每個伺服器 24 小時內最多 5 場。
- `/quiz start [題數] [天數]` - 開一場遊戲（預設 10 題、最近 30 天的對話；天數可填 1～1095，最長三年）。訊息太多時會從整段期間平均取樣
- `/quiz stop` - 結束進行中的遊戲（開局的人或管理員）
- `/quiz optout`、`/quiz optin` - 不要／恢復讓自己的訊息被讀取與傳送給 AI

### 管理員指令
- `/quiz setup <是否開放>` - 允許或禁止把目前頻道的對話傳送給 Gemini 出題，預設禁止。請只在成員都年滿 18 歲的伺服器開放（需要管理伺服器權限）
- `/settings` - 開啟機器人設定面板（需要管理伺服器權限）
  - 切換播放列表支援開關
- `/music_debug` - 切換音樂系統除錯日誌模式（需要管理伺服器權限）

## 🏗️ 專案結構

```
BillCipherrr-DC_bot_mujica/
├── bot.py                 # 機器人主程式入口
├── database.py            # SQLite 資料庫功能
├── requirements.txt       # Python 依賴套件
├── cogs/
│   ├── music.py          # 音樂播放邏輯
│   ├── quiz.py           # 問答遊戲
│   └── history.py        # 歷史記錄指令
└── views/
    ├── player_view.py    # 互動式播放器介面
    ├── quiz_view.py      # 問答遊戲大廳與作答按鈕
    └── settings_view.py  # 管理員設定面板
```

## 🔧 配置說明

### YouTube API 設定
1. 前往 [Google Cloud Console](https://console.cloud.google.com/)
2. 建立新專案
3. 啟用 YouTube Data API v3
4. 建立憑證（API 金鑰）
5. 將 API 金鑰加入 `.env` 檔案

### Discord 機器人設定
1. 前往 [Discord 開發者入口](https://discord.com/developers/applications)
2. 建立新應用程式
3. 進入「Bot」區塊並建立機器人
4. 啟用以下特權閘道意圖（Privileged Gateway Intents）：
   - Message Content Intent（訊息內容意圖）
   - Server Members Intent（伺服器成員意圖）
5. 複製機器人 Token 到 `.env` 檔案
6. 邀請機器人時需要以下權限：
   - 發送訊息
   - 讀取訊息歷史（問答遊戲使用）
   - 嵌入連結
   - 連接語音
   - 說話
   - 使用語音活動

## 🎨 功能詳解

### 推薦系統
機器人使用 YouTube API 根據以下條件尋找相關影片：
- 當前播放的歌曲
- 防止重複推薦
- 過濾最近播放的歌曲（最近 20 首）
- 標題正規化以避免重新上傳的版本

### 資料庫架構
- **songs**：儲存歌曲的唯一 URL、標題和時長
- **play_history**：記錄每次播放，包含伺服器、使用者和時間戳記

## 🛠️ 依賴套件

- `discord.py[voice]` - Discord API 封裝，包含語音支援
- `yt-dlp` - YouTube 影片/音訊下載器
- `python-dotenv` - 環境變數管理
- `google-api-python-client` - YouTube API 客戶端

## 📝 注意事項

- 機器人啟動時會自動同步斜線指令
- 語音支援需要 Opus 函式庫（自動載入）
- SQLite 資料庫在首次執行時自動建立
- 播放列表支援可依伺服器停用以提升效能
- 播放器按鈕與 `/leave` 只有同一語音頻道的人，或有「管理伺服器」權限的人可以使用
- 重新啟動後，若語音頻道仍有人且中斷未超過 6 小時，會自動接續播放
- 資料庫每天自動備份，保留最近 7 份

## 🐛 疑難排解

**機器人無法加入語音頻道：**
- 確認 FFmpeg 已正確安裝
- 檢查 Opus 函式庫是否已載入（查看控制台輸出）

**串流經常出現 403 錯誤／控制台印出「找不到 node 執行檔」：**
- 安裝 Node.js 20+（見安裝步驟 4），並確認在執行 `python bot.py` 的同一個終端機/環境中 `node --version` 有效
- Windows 上，新安裝的 PATH 只對之後新開啟的終端機生效——裝完 Node 後請重開終端機並重新啟用虛擬環境/conda 環境

**推薦功能無法使用：**
- 驗證 YouTube API 金鑰是否已設定在 `.env`
- 檢查 API 配額限制

**指令沒有顯示：**
- 等待幾分鐘讓 Discord 同步指令
- 嘗試移除並重新邀請機器人

## 📄 授權

本專案為開源專案，採用 MIT 授權條款。

## 🤝 貢獻

歡迎貢獻、回報問題和功能請求！

## 👤 作者

BillCipherrr

---

使用 discord.py 用 ❤️ 製作
