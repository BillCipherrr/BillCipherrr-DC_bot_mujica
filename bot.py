
import asyncio
import logging
import os
import socket
import struct
import sys
import time

import aiohttp
import discord
from aiohttp import client_exceptions
from discord.ext import commands
from dotenv import load_dotenv

import database
from services.alerts import send_alert

# 載入 .env 檔案中的環境變數
load_dotenv()

# --- 設定 ---
TOKEN = os.getenv("DISCORD_TOKEN")
if not TOKEN:
    raise ValueError("錯誤：請在 .env 檔案中設定 DISCORD_TOKEN") 
INTENTS = discord.Intents.default()
INTENTS.message_content = True # 允許讀取訊息內容
INTENTS.voice_states = True    # 允許讀取語音狀態

# --- 日誌設定 ---
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# --- 確保 Opus 已載入 ---
# 某些系統不會自動找到 libopus，手動指定共享庫名稱避免語音連線立即斷線
if not discord.opus.is_loaded():
    _opus_candidates = [
        'libopus.so.0',          # Ubuntu/Debian
        'libopus.so.1',          # 部分 Linux 發行版
        '/opt/homebrew/lib/libopus.dylib',   # macOS Apple Silicon (Homebrew)
        '/usr/local/lib/libopus.dylib',      # macOS Intel (Homebrew)
        'opus',
    ]
    if sys.platform == 'win32':
        # Windows 沒有系統套件管理器可裝 libopus，但 discord.py 官方套件本身就在
        # discord/bin/ 內附上對應位元數的 libopus DLL，只是 load_opus() 不會自動找到它。
        _bitness = 'x64' if struct.calcsize('P') * 8 > 32 else 'x86'
        _opus_candidates.insert(0, os.path.join(
            os.path.dirname(discord.opus.__file__), 'bin', f'libopus-0.{_bitness}.dll'
        ))
    for _lib in _opus_candidates:
        try:
            discord.opus.load_opus(_lib)
            print(f"Opus loaded with {_lib}")
            break
        except OSError:
            continue
    else:
        print("警告：無法載入 Opus，語音功能將失敗")
else:
    print("Opus already loaded")

# --- Bot 初始化 ---
# 斷線超過這個時間，恢復後才發通知；短暫斷線很常見，不需要打擾管理者
LONG_OUTAGE = 5 * 60  # 秒


def create_bot(offline_since: float | None = None) -> commands.Bot:
    """建立並回傳新的 Bot 實例。

    `offline_since` 是目前這次斷線開始的時間（time.monotonic()）；連上後若中斷過久會發通知。
    """
    connector = aiohttp.TCPConnector(family=socket.AF_INET, ttl_dns_cache=300)
    bot = commands.Bot(command_prefix='/', intents=INTENTS, connector=connector)

    @bot.event
    async def on_ready():
        """當機器人準備好時執行的事件"""
        bot.was_ready = True
        print(f'Logged in as {bot.user.name}')
        print(f'Bot ID: {bot.user.id}')
        print('------')
        # 同步斜線指令
        try:
            synced = await bot.tree.sync()
            print(f"Synced {len(synced)} command(s)")
        except Exception as e:
            print(f"Failed to sync commands: {e}")
            logger.error("Failed to sync commands", exc_info=e)

        nonlocal offline_since
        if offline_since is not None:
            outage, offline_since = time.monotonic() - offline_since, None
            if outage >= LONG_OUTAGE:
                await send_alert(f"與 Discord 的連線中斷了約 {outage / 60:.0f} 分鐘，現已恢復。")

    return bot


async def load_cogs(bot: commands.Bot):
    """載入所有在 cogs 資料夾中的模組"""
    for filename in os.listdir('./cogs'):
        if filename.endswith('.py'):
            try:
                await bot.load_extension(f'cogs.{filename[:-3]}')
                print(f'Loaded cog: {filename}')
            except Exception as e:
                print(f'Failed to load cog {filename}: {e}')
                logger.error("Failed to load cog %s", filename, exc_info=e)
                await send_alert(f"功能模組 {filename} 載入失敗，相關指令無法使用：{type(e).__name__}")


def _retry_delay(attempt: int) -> int:
    """根據重試次數計算延遲秒數（上限 60 秒）。"""
    return min(60, 2 ** min(attempt, 6))


def _outage_start(bot: commands.Bot, offline_since: float | None) -> float:
    """這次斷線從何時開始：曾經連上過就重新計時，否則沿用先前的時間。"""
    if offline_since is None or getattr(bot, 'was_ready', False):
        return time.monotonic()
    return offline_since


async def start_bot_with_retry():
    """以手動重試方式啟動 Bot，避免網路逾時時直接崩潰。"""
    attempt = 0
    offline_since = None
    while True:
        bot = create_bot(offline_since)
        try:
            async with bot:
                await load_cogs(bot)
                # 關閉 discord.py 內建重連流程，避免極端網路狀況下觸發 ws 為 None 的已知崩潰路徑
                await bot.start(TOKEN, reconnect=False)
                return
        except (client_exceptions.ClientError, asyncio.TimeoutError, discord.GatewayNotFound) as e:
            offline_since = _outage_start(bot, offline_since)
            attempt += 1
            delay = _retry_delay(attempt)
            logger.warning("Discord Gateway 連線失敗（第 %s 次）：%s", attempt, e)
            logger.info("%s 秒後重試連線...", delay)
            await asyncio.sleep(delay)
        except RuntimeError as e:
            if "Session is closed" not in str(e):
                raise
            offline_since = _outage_start(bot, offline_since)
            attempt += 1
            delay = _retry_delay(attempt)
            logger.warning("Discord HTTP Session 已關閉（第 %s 次）：%s", attempt, e)
            logger.info("%s 秒後重建連線...", delay)
            await asyncio.sleep(delay)
        except Exception:
            raise

async def main():
    """主函式，用來啟動機器人"""
    # 初始化資料庫
    database.setup_database()
    await start_bot_with_retry()

if __name__ == "__main__":
    # 為了在 Windows 和 Linux 上都能正常運作
    # 我們使用 asyncio.run() 來啟動非同步主函式
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Bot is shutting down...")

