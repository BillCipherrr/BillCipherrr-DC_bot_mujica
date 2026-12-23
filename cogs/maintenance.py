"""維護工作：每日備份資料庫。"""
import asyncio
import logging
import os

from discord.ext import commands, tasks

import database
from services.alerts import send_alert

logger = logging.getLogger(__name__)


class MaintenanceCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.backup_dir = os.getenv("BACKUP_DIR") or "./backups"

    async def cog_load(self):
        self.daily_backup.start()

    async def cog_unload(self):
        self.daily_backup.cancel()

    @tasks.loop(hours=24)
    async def daily_backup(self):
        """啟動時先備份一次，之後每 24 小時一次。"""
        try:
            path = await asyncio.to_thread(database.backup_database, self.backup_dir)
            logger.info("資料庫已備份到 %s", path)
        except Exception as e:
            logger.error("資料庫備份失敗", exc_info=e)
            await send_alert(f"資料庫備份失敗：{e}")


async def setup(bot: commands.Bot):
    await bot.add_cog(MaintenanceCog(bot))
