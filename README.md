# Discord Music Bot - Mujica

[中文版](./README_zh-TW.md) | English

A feature-rich Discord music bot built with discord.py, supporting playback from various audio/video platforms via yt-dlp, intelligent recommendations, and comprehensive playlist management.

## ✨ Features

### 🎵 Core Music Features
- **Multi-Platform Support**: Play individual songs or entire playlists from various audio/video platforms via yt-dlp
- **Queue Management**: Intelligent queue system with visual display in player
- **Multiple Loop Modes**:
  - None: Play songs in order
  - Single Song: Repeat current song
  - Queue: Repeat entire queue
  - Shuffle: Random playback
  - Recommend: Auto-play recommended songs based on current track
- **Volume Control**: Adjustable volume with persistent settings per server
- **Real-time Progress**: Live progress bar with 10-second auto-update

### 🤖 Smart Features
- **Intelligent Recommendations**: YouTube API-powered song recommendations with duplicate detection
- **Auto-disconnect**: Automatically leaves channel after 5 minutes of inactivity
- **Playlist Support**: Server administrators can enable/disable playlist support
- **Play History**: Track and display user and server listening history

### 🎮 Interactive Controls
- **Button-based Player**: Intuitive control interface with:
  - Play/Pause toggle
  - Skip to next song
  - Volume adjustment
  - Loop mode toggles
- **Progress Display**: Shows current position, duration, and visual progress bar
- **Queue Preview**: Display upcoming songs directly in player embed

### 📊 History & Statistics
- **User History**: View personal listening history with play counts
- **Server History**: Server-wide playback statistics
- **SQLite Database**: Persistent storage for songs and play history

## 📋 Prerequisites

- Python 3.8 or higher
- FFmpeg installed on your system
- Node.js 20+ installed and on PATH (optional, but recommended — see note below)
- Discord Bot Token
- YouTube Data API v3 Key (optional, for recommendation features)

## 🚀 Installation

1. **Clone the repository**
```bash
git clone https://github.com/yourusername/BillCipherrr-DC_bot_mujica.git
cd BillCipherrr-DC_bot_mujica
```

2. **Install dependencies**
```bash
pip install -r requirements.txt
```

3. **Install FFmpeg**
   - **Ubuntu/Debian**: `sudo apt-get install ffmpeg`
   - **macOS**: `brew install ffmpeg`
   - **Windows**: Download from [ffmpeg.org](https://ffmpeg.org/download.html)

4. **Install Node.js (recommended)**

   yt-dlp uses Node.js as a JavaScript runtime to decrypt YouTube's signature and unlock the stronger `web`/`web safari` clients. Without it, yt-dlp silently falls back to the JS-less `android_vr` client, which is much more prone to 403 errors on stream URLs.
   - **Windows**: `winget install --id OpenJS.NodeJS.LTS -e` (open a **new** terminal afterward so the updated PATH takes effect)
   - **Ubuntu/Debian**: `sudo apt-get install nodejs` or install via [nvm](https://github.com/nvm-sh/nvm)
   - **macOS**: `brew install node`

   Verify with `node --version` (needs to be v20+). If the bot prints `警告：找不到 node 執行檔` (or the English equivalent) on startup, Node isn't on the PATH of the process running the bot.

5. **Set up environment variables**

Create a `.env` file in the project root:
```env
DISCORD_TOKEN=your_discord_bot_token_here
YOUTUBE_API_KEY=your_youtube_api_key_here
# Optional
GEMINI_API_KEY=your_gemini_key_for_quiz  # must be a paid-tier key; free-tier content is used to improve Google products
QUIZ_MODEL=gemini-3.8-flash
QUIZ_MONTHLY_BUDGET_USD=8
ALERT_WEBHOOK_URL=discord_webhook_url_for_alerts
BACKUP_DIR=backup_folder (default ./backups; another disk is recommended)
```

6. **Run the bot**
```bash
python bot.py
```

## 🖥️ Auto-start on Boot with systemd (Linux)

For a Linux server, you can have the bot start automatically on boot, run inside a dedicated conda environment (e.g. `DC_bot`), restart itself instantly if it crashes, and get checked every 10 minutes by a watchdog in case it ever stops running. This uses two systemd units plus a timer — no cron, no long-lived passwordless sudo required.

**1. Main service** — `/etc/systemd/system/dc-bot-mujica.service`
```ini
[Unit]
Description=DC_bot Mujica Discord Music Bot
After=network-online.target
Wants=network-online.target
StartLimitIntervalSec=600
StartLimitBurst=10

[Service]
Type=simple
User=<your-linux-username>
Group=<your-linux-username>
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
`ExecStart` points directly at the `DC_bot` conda environment's `python` binary, so the bot always runs with that environment's dependencies regardless of whether the shell that triggers it has `conda activate`d anything. `Restart=always` restarts the process within 10 seconds of a crash.

**2. Watchdog service** — `/etc/systemd/system/dc-bot-mujica-watchdog.service`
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
Every 10 minutes this checks whether the main service is active and, if not, resets any failure state and starts it again — a backstop for cases `Restart=always` doesn't cover (e.g. the service was manually stopped, or hit its crash-loop start limit).

**Install (requires sudo, one-time):**
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now dc-bot-mujica.service
sudo systemctl enable --now dc-bot-mujica-watchdog.timer
```

**Check status / logs:**
```bash
systemctl status dc-bot-mujica.service
journalctl -u dc-bot-mujica.service -f
systemctl list-timers dc-bot-mujica-watchdog.timer
```

**Undo / uninstall:**
```bash
sudo systemctl disable --now dc-bot-mujica.service
sudo systemctl disable --now dc-bot-mujica-watchdog.timer
sudo rm /etc/systemd/system/dc-bot-mujica.service
sudo rm /etc/systemd/system/dc-bot-mujica-watchdog.service
sudo rm /etc/systemd/system/dc-bot-mujica-watchdog.timer
sudo systemctl daemon-reload
sudo systemctl reset-failed
```
This stops both units, removes autostart-on-boot, deletes the unit files, and clears them from systemd's state — the bot goes back to needing to be started manually with `python bot.py`.

## 🎯 Commands

### Music Commands
- `/play <url>` - Play a song or playlist from supported platforms
- `/leave` - Disconnect bot and clear queue
- `/sites` - View supported audio/video platforms

### Player Controls (Button Interface)
- **⏸️ Pause** - Pause/Resume playback
- **⏭️ Skip** - Skip to next song
- **🔁 Loop One** - Toggle single song repeat
- **🔁 Loop Queue** - Toggle queue repeat
- **🔀 Shuffle** - Toggle shuffle mode
- **🎲 Recommend** - Toggle auto-recommendation mode
- **🔊 Volume** - Adjust playback volume

### History Commands
- `/history user [user]` - View a user's listening history in this server
- `/history server` - View server-wide listening history

### Quiz Commands
Google Gemini writes multiple-choice questions about the channel's past conversations, and each answer links to the message it came from. Needs at least 30 usable messages, and the bot needs the Read Message History permission. Limited to 5 games per server every 24 hours.
- `/quiz start [questions] [days]` - Start a game (default: 10 questions from the last 30 days; `days` accepts 1-1095, up to three years). When there are too many messages, they are sampled evenly across the period
- `/quiz stop` - End the current game (host or admins)
- `/quiz optout`, `/quiz optin` - Stop / resume having your own messages read and sent to the AI

### Admin Commands
- `/quiz setup <enabled>` - Allow or forbid sending the current channel's history to Gemini, off by default. Only enable it in servers where every member is 18 or older (requires Manage Server permission)
- `/settings` - Open bot settings panel (requires Manage Server permission)
  - Toggle playlist support on/off
- `/music_debug` - Toggle music system debug logging (requires Manage Server permission)

## 🏗️ Project Structure

```
BillCipherrr-DC_bot_mujica/
├── bot.py                 # Main bot entry point
├── database.py            # SQLite database functions
├── requirements.txt       # Python dependencies
├── cogs/
│   ├── music.py          # Music playback logic
│   ├── quiz.py           # Quiz game
│   └── history.py        # History tracking commands
└── views/
    ├── player_view.py    # Interactive player UI
    ├── quiz_view.py      # Quiz lobby and answer buttons
    └── settings_view.py  # Admin settings panel
```

## 🔧 Configuration

### YouTube API Setup
1. Go to [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project
3. Enable YouTube Data API v3
4. Create credentials (API Key)
5. Add the API key to your `.env` file

### Discord Bot Setup
1. Go to [Discord Developer Portal](https://discord.com/developers/applications)
2. Create a new application
3. Go to "Bot" section and create a bot
4. Enable the following Privileged Gateway Intents:
   - Message Content Intent
   - Server Members Intent
5. Copy the bot token to your `.env` file
6. Invite the bot with these permissions:
   - Send Messages
   - Read Message History (used by the quiz)
   - Embed Links
   - Connect
   - Speak
   - Use Voice Activity

## 🎨 Features in Detail

### Recommendation System
The bot uses YouTube API to find related videos based on:
- Current playing song
- Prevents duplicate recommendations
- Filters out recently played songs (last 20 tracks)
- Normalizes titles to avoid re-uploads

### Database Schema
- **songs**: Stores unique songs with URL, title, and duration
- **play_history**: Records every play with guild, user, timestamp

## 🛠️ Dependencies

- `discord.py[voice]` - Discord API wrapper with voice support
- `yt-dlp` - YouTube video/audio downloader
- `python-dotenv` - Environment variable management
- `google-api-python-client` - YouTube API client

## 📝 Notes

- The bot automatically syncs slash commands on startup
- Opus library is required for voice support (auto-loaded)
- SQLite database is created automatically on first run
- Playlist support can be disabled per server for performance
- Player buttons and `/leave` are limited to people in the bot's voice channel or with Manage Server
- After a restart, the queue resumes if someone is still in the channel and less than 6 hours have passed
- The database is backed up daily; the newest 7 copies are kept

## 🐛 Troubleshooting

**Bot doesn't join voice channel:**
- Ensure FFmpeg is properly installed
- Check that Opus library is loaded (console output)

**Streams frequently fail with 403 errors / console shows "找不到 node 執行檔":**
- Install Node.js 20+ (see Installation step 4) and make sure `node --version` works in the same terminal/session that runs `python bot.py`
- On Windows, PATH changes from a fresh install only apply to newly opened terminals — restart your terminal and reactivate your virtualenv/conda env after installing Node

**Recommendations not working:**
- Verify YouTube API key is set in `.env`
- Check API quota limits

**Commands not appearing:**
- Wait a few minutes for Discord to sync commands
- Try removing and re-inviting the bot

## 📄 License

This project is open source and available under the MIT License.

## 🤝 Contributing

Contributions, issues, and feature requests are welcome!

## 👤 Author

BillCipherrr

---

Made with ❤️ using discord.py
