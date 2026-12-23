import asyncio
import logging
import os
import tempfile

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

from mujica.context import PlayContext
from mujica.urls import truncate
from services.voice import connect_voice

MINIMAX_MODEL = "speech-2.8-turbo"
BUSY_MESSAGE = "❌ 機器人目前正在播放其他內容，請稍後再試。"


class TTSCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.minimax_api_key = os.getenv("MINIMAX_API_KEY")
        self.logger = logging.getLogger(__name__)
        if not self.minimax_api_key:
            print("警告：未找到 MINIMAX_API_KEY 環境變數，TTS 功能將無法使用。")

    @app_commands.command(name="tts", description="使用 MiniMax 將文字轉為語音並播放")
    @app_commands.describe(
        text="要轉換為語音的文字",
        voice="moss_audio_98193709-7850-11f0-bb73-1e2a4cfcd245", ##AI王瑞賢
        speed="語速 (預設: 1.0)",
        volume="音量 (預設: 1.0)"
    )
    async def tts(self, interaction: discord.Interaction, text: str, voice: str = "female-shaonv", speed: float = 1.0, volume: float = 1.0):
        if not self.minimax_api_key:
            await interaction.response.send_message("❌ TTS 功能未正確設定，請聯絡管理員設定 `MINIMAX_API_KEY`。", ephemeral=True)
            return

        if not interaction.user.voice or not interaction.user.voice.channel:
            await interaction.response.send_message("❌ 您需要先加入一個語音頻道！", ephemeral=True)
            return

        if len(text) > 300:
            await interaction.response.send_message("❌ 文字長度不得超過 300 字，請縮短後重試。", ephemeral=True)
            return

        await interaction.response.defer()

        guild = interaction.guild
        # 先檢查再移動頻道，否則會把正在播歌的機器人拉走
        if self._is_busy(guild):
            await interaction.followup.send(BUSY_MESSAGE, ephemeral=True)
            return

        try:
            voice_client = await connect_voice(interaction.user.voice.channel, self._voice_lock(guild.id))
        except RuntimeError as e:
            await interaction.followup.send(str(e), ephemeral=True)
            return

        # Prepare HTTP request to MiniMax
        url = "https://api.minimax.io/v1/t2a_v2"
        headers = {
            'Authorization': f'Bearer {self.minimax_api_key}',
            'Content-Type': 'application/json'
        }

        payload = {
            "model": MINIMAX_MODEL,
            "text": text,
            "stream": False,
            "output_format": "hex",
            "voice_setting": {
                "voice_id": voice,
                "speed": speed,
                "vol": volume,
                "pitch": 0
            },
            "audio_setting": {
                "sample_rate": 32000,
                "bitrate": 128000,
                "format": "mp3",
                "channel": 1
            }
        }

        try:
            async with aiohttp.ClientSession() as session, session.post(url, headers=headers, json=payload) as response:
                if response.status != 200:
                    err_text = await response.text()
                    await interaction.followup.send(f"❌ MiniMax API 錯誤: HTTP {response.status} - {truncate(err_text, 500)}")
                    return

                data = await response.json()

                if "base_resp" in data and data["base_resp"]["status_code"] != 0:
                    await interaction.followup.send(f"❌ API 回傳錯誤: {data['base_resp']['status_msg']}")
                    return

                if not data.get("data") or "audio" not in data["data"]:
                    await interaction.followup.send("❌ API 回傳資料格式不符。")
                    return

                hex_audio = data["data"]["audio"]
                if not hex_audio:
                    await interaction.followup.send("❌ API 回傳音檔為空。")
                    return

                audio_bytes = bytes.fromhex(hex_audio)

            # 等待 API 的這幾秒內，音樂可能已經開始播放；從這裡到 play() 之間不能有 await
            if self._is_busy(guild):
                await interaction.followup.send(BUSY_MESSAGE, ephemeral=True)
                return

            fd, temp_path = tempfile.mkstemp(suffix=".mp3")
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(audio_bytes)
                ctx = PlayContext.from_interaction(interaction)
                voice_client.play(
                    discord.FFmpegPCMAudio(temp_path), after=lambda error: self._after_tts(ctx, temp_path, error)
                )
            except Exception:
                self._remove_file(temp_path)
                raise
            await interaction.followup.send(f"🗣️ **播放語音:** {text[:50]}{'...' if len(text) > 50 else ''}")

        except Exception as e:
            self.logger.error("tts command error", exc_info=e)
            await interaction.followup.send(f"❌ 發生未預期錯誤: {e}")

    def _music(self):
        return self.bot.get_cog("MusicCog")

    def _voice_lock(self, guild_id: int) -> asyncio.Lock:
        music = self._music()
        return music.get_state(guild_id).voice_lock if music else asyncio.Lock()

    def _is_busy(self, guild: discord.Guild) -> bool:
        """正在播放、暫停中，或音樂正準備播下一首。

        暫停中也算：discord.py 允許在暫停時 play()，但會直接丟掉原本的歌。
        """
        vc = guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            return True
        music = self._music()
        return bool(music and music.get_state(guild.id).play_lock.locked())

    def _remove_file(self, path: str):
        try:
            os.remove(path)
        except OSError as e:
            self.logger.warning("刪除暫存檔 %s 失敗: %s", path, e)

    def _after_tts(self, ctx: PlayContext, temp_path: str, error: Exception | None):
        """voice_client 的 after 回呼（在播放執行緒執行）。"""
        self._remove_file(temp_path)
        if error:
            self.logger.error("TTS 播放錯誤: %s", error)
        asyncio.run_coroutine_threadsafe(self._resume_music(ctx), self.bot.loop)

    async def _resume_music(self, ctx: PlayContext):
        """TTS 播完後，接著播放期間點的歌；沒有歌就開始閒置計時。"""
        music = self._music()
        if music is None or ctx.guild.voice_client is None or self._is_busy(ctx.guild):
            return
        if music.get_queue(ctx.guild.id):
            await music.play_next(ctx)
        else:
            await music.start_disconnect_timer(ctx)


async def setup(bot: commands.Bot):
    await bot.add_cog(TTSCog(bot))
