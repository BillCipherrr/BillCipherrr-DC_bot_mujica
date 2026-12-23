"""語音頻道連線（依賴 discord，由各個 cog 共用）。"""
import asyncio
import logging

import discord

logger = logging.getLogger(__name__)


async def connect_voice(channel: discord.VoiceChannel, lock: asyncio.Lock) -> discord.VoiceClient:
    """安全地連接到語音頻道，處理 stale client、4017、timeout 等情況。

    `lock` 是該 guild 的語音連線鎖；音樂與 TTS 必須傳入同一把，避免同時連線。
    回傳 VoiceClient，連線失敗時拋出 RuntimeError 並附帶使用者可讀訊息。
    """
    guild = channel.guild

    async with lock:
        vc = guild.voice_client

        # 1) 已連上同一頻道 → 直接重用
        if vc and vc.is_connected() and vc.channel and vc.channel.id == channel.id:
            return vc

        # 2) 已連上不同頻道 → 移動
        if vc and vc.is_connected() and vc.channel and vc.channel.id != channel.id:
            try:
                await vc.move_to(channel)
                return vc
            except Exception as e:
                logger.debug("Ignoring cleanup error: %s", e, exc_info=e)  # 移動失敗就走下面的清理流程

        # 3) 存在但狀態異常（半殘留） → 強制斷開再重連
        if vc:
            try:
                await vc.disconnect(force=True)
            except Exception as e:
                logger.debug("Ignoring cleanup error: %s", e, exc_info=e)
            await asyncio.sleep(0.5)

        # 4) 嘗試連線（最多 2 次）
        last_error = None
        for attempt in range(2):
            try:
                vc = await channel.connect(timeout=30.0, reconnect=True)
                return vc
            except asyncio.TimeoutError:
                last_error = "語音連線逾時，請稍後再試。"
                logger.warning("Voice connect timeout (attempt %d) for guild %s", attempt + 1, guild.id)
            except discord.errors.ConnectionClosed as e:
                code = getattr(e, 'code', None)
                if code == 4017:
                    raise RuntimeError(
                        "⚠️ 語音連線失敗 (close code 4017)：Discord 要求端對端加密 (DAVE) 語音協定，"
                        "但目前使用的 discord.py 版本尚未支援。\n"
                        "請嘗試：\n"
                        "1. 升級 discord.py 至最新版本：`pip install -U discord.py[voice]`\n"
                        "2. 若仍無法解決，可改用支援 DAVE 協定的分支（如 py-cord）。\n"
                        "3. 或者在 Discord 伺服器設定中，暫時關閉語音頻道的端對端加密要求。"
                    )
                last_error = f"語音連線被關閉 (code {code})，請稍後再試。"
                logger.warning("Voice connect closed with code %s (attempt %d)", code, attempt + 1)
            except discord.ClientException as e:
                last_error = f"語音連線錯誤：{e}"
                logger.warning("Voice ClientException (attempt %d): %s", attempt + 1, e)
            except Exception as e:
                last_error = f"語音連線發生未預期錯誤：{e}"
                logger.error("Unexpected voice connect error (attempt %d)", attempt + 1, exc_info=e)

            # 連線失敗後清理可能殘留的 voice client
            stale_vc = guild.voice_client
            if stale_vc:
                try:
                    await stale_vc.disconnect(force=True)
                except Exception as e:
                    logger.debug("Ignoring cleanup error: %s", e, exc_info=e)

            if attempt < 1:
                await asyncio.sleep(1.5)

        raise RuntimeError(f"❌ 無法加入語音頻道：{last_error}")


async def ensure_can_control(interaction: discord.Interaction) -> bool:
    """只有和機器人在同一語音頻道的人，或有「管理伺服器」權限的人可以操作播放。

    不符合時會直接回覆使用者並回傳 False。
    """
    vc = interaction.guild.voice_client
    voice = interaction.user.voice
    if (
        vc is None
        or (voice and voice.channel and voice.channel.id == vc.channel.id)
        or interaction.user.guild_permissions.manage_guild
    ):
        return True
    await interaction.response.send_message("❌ 您需要和機器人在同一個語音頻道才能操作播放。", ephemeral=True)
    return False
