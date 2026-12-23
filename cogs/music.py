import asyncio
import logging
import os
import sqlite3
import time
from collections import deque

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands, tasks

import database
from mujica.context import PlayContext
from mujica.recommendation import recommend
from mujica.session import PlaybackSession, SavedUser
from mujica.song import Song
from mujica.state import GuildState
from mujica.urls import extract_video_id, normalize_youtube_url, truncate
from mujica.ytdlp import YDL_OPTS_INFO_EXTRACT, YDL_OPTS_STREAM, build_ffmpeg_options
from services.alerts import send_alert
from services.voice import connect_voice, ensure_can_control

# 匯入其他的 View
from views.player_view import LoopMode, PlayerView
from views.settings_view import SettingsView

# play_next 連續失敗時的重試節流設定，避免對來源（YouTube 等）連續轟炸。
# 每次重試 get_recommendation 都會挑一首「不同」的歌（有 dedup），單一影片被
# YouTube SABR-only 實驗擋下並不代表下一首也會失敗，因此上限給高一點、
# 讓自動播放能撐過一連串倒楣的 403，而不用使用者手動重新觸發。
MAX_CONSECUTIVE_PLAY_FAILURES = 8
PLAY_FAILURE_RETRY_DELAY = 2  # 秒
IDLE_DISCONNECT_DELAY = 300  # 秒
# 佇列快照超過這個時間就不再還原，避免隔天開機突然播起昨天的歌
SESSION_MAX_AGE = 6 * 60 * 60  # 秒


class MusicCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.states: dict[int, GuildState] = {}  # guild_id -> 該 guild 的所有播放狀態
        self.global_debug_default = os.getenv("MUSIC_DEBUG", "false").lower() in ("1", "true", "yes", "on")
        self.logger = logging.getLogger(__name__)
        self._restored = False
        self._unloading = False

    def is_debug_enabled(self, guild_id: int) -> bool:
        mode = self.get_state(guild_id).debug_mode
        return self.global_debug_default if mode is None else mode

    def set_debug_mode(self, guild_id: int, enabled: bool):
        self.get_state(guild_id).debug_mode = enabled
        self._save_settings(guild_id)

    def debug_log(self, guild_id: int, message: str, *args):
        if self.is_debug_enabled(guild_id):
            self.logger.info("[MUSIC_DEBUG][Guild %s] " + message, guild_id, *args)

    def _get_voice_lock(self, guild_id: int) -> asyncio.Lock:
        """取得 per-guild 的語音連線鎖。"""
        return self.get_state(guild_id).voice_lock

    def _get_play_lock(self, guild_id: int) -> asyncio.Lock:
        """取得 per-guild 的 play_next 鎖，避免同一 guild 同時有多個
        play_next() 在跑（例如 after_playing 回呼與例外重試同時觸發），
        導致互相搶著呼叫 voice_client.play() 而炸出 Already playing audio。"""
        return self.get_state(guild_id).play_lock

    async def ensure_voice_connection(self, channel: discord.VoiceChannel) -> discord.VoiceClient:
        """安全地連接到語音頻道；失敗時拋出附帶使用者可讀訊息的 RuntimeError。"""
        return await connect_voice(channel, self._get_voice_lock(channel.guild.id))

    # --- 輔助函式 ---
    def get_state(self, guild_id: int) -> GuildState:
        """取得（必要時建立）該 guild 的狀態。"""
        state = self.states.get(guild_id)
        if state is None:
            state = self.states[guild_id] = GuildState()
            settings = database.get_guild_settings(guild_id)
            if settings:
                state.playlist_enabled = bool(settings['playlist_enabled'])
                state.debug_mode = None if settings['debug_mode'] is None else bool(settings['debug_mode'])
        return state

    def get_queue(self, guild_id: int) -> deque: return self.get_state(guild_id).queue
    def get_loop_mode(self, guild_id: int) -> LoopMode: return self.get_state(guild_id).loop_mode
    def set_loop_mode(self, guild_id: int, mode: LoopMode): self.get_state(guild_id).loop_mode = mode
    def get_current_song(self, guild_id: int): return self.get_state(guild_id).current_song
    def set_current_song(self, guild_id: int, song_info): self.get_state(guild_id).current_song = song_info
    def get_player_message(self, guild_id: int): return self.get_state(guild_id).player_message
    def set_player_message(self, guild_id: int, message): self.get_state(guild_id).player_message = message
    def get_player_view(self, guild_id: int): return self.get_state(guild_id).player_view
    def set_player_view(self, guild_id: int, view): self.get_state(guild_id).player_view = view
    def get_volume(self, guild_id: int) -> float: return self.get_state(guild_id).volume
    def is_playlist_enabled(self, guild_id: int) -> bool: return self.get_state(guild_id).playlist_enabled
    def set_playlist_enabled(self, guild_id: int, enabled: bool):
        self.get_state(guild_id).playlist_enabled = enabled
        self._save_settings(guild_id)

    def _save_settings(self, guild_id: int):
        state = self.get_state(guild_id)
        database.save_guild_settings(guild_id, state.playlist_enabled, state.debug_mode)

    # --- 重啟後接續播放 ---
    def save_session(self, guild_id: int):
        """儲存目前歌曲與佇列；沒有東西在播放時刪除快照。

        存檔失敗只會影響重啟後的還原，不能中斷正在進行的播放。
        """
        if self._unloading:
            return  # 關閉過程會中斷播放，不能因此清掉要留給下次啟動的快照
        state = self.get_state(guild_id)
        ctx = state.last_ctx
        voice_client = ctx.guild.voice_client if ctx else None
        try:
            if state.current_song is None:
                database.delete_playback_session(guild_id)
            elif voice_client and voice_client.channel:
                database.save_playback_session(guild_id, PlaybackSession.capture(
                    voice_channel_id=voice_client.channel.id,
                    text_channel_id=ctx.channel.id,
                    user_id=ctx.user.id,
                    loop_mode=state.loop_mode,
                    songs=[state.current_song, *state.queue],
                ).to_json())
        except sqlite3.Error as e:
            self.logger.error("儲存播放佇列失敗 (guild %s)", guild_id, exc_info=e)

    @commands.Cog.listener()
    async def on_ready(self):
        if self._restored:
            return  # on_ready 在重新連線時也會觸發，只在啟動後還原一次
        self._restored = True
        for row in database.load_playback_sessions():
            try:
                await self._restore_session(row['guild_id'], row['data'], row['saved_at'])
            except Exception as e:
                self.logger.error("還原播放佇列失敗 (guild %s)", row['guild_id'], exc_info=e)
                database.delete_playback_session(row['guild_id'])

    async def _restore_session(self, guild_id: int, data: str, saved_at: int):
        guild = self.bot.get_guild(guild_id)
        state = self.get_state(guild_id)
        if guild is None or state.current_song or state.queue:
            return  # 伺服器暫時無法使用，或使用者已經自己重新點歌
        session = PlaybackSession.from_json(data)
        voice_channel = guild.get_channel(session.voice_channel_id)
        text_channel = guild.get_channel_or_thread(session.text_channel_id)
        listeners = set(voice_channel.voice_states) - {self.bot.user.id} if voice_channel else set()
        if time.time() - saved_at > SESSION_MAX_AGE or not text_channel or not listeners:
            database.delete_playback_session(guild_id)
            return

        state.queue.extend(session.restore_songs(guild.get_member))
        state.loop_mode = LoopMode[session.loop_mode]
        await self.ensure_voice_connection(voice_channel)
        await text_channel.send("🔄 機器人剛重新啟動，接續播放先前的佇列。")
        user = guild.get_member(session.user_id) or SavedUser(session.user_id)
        await self.play_next(PlayContext(guild=guild, channel=text_channel, user=user))

    async def cog_unload(self):
        self._unloading = True
        for guild_id, state in self.states.items():
            state.play_run += 1  # 讓關閉時觸發的 after 回呼與重試全部失效
            self.cancel_disconnect_timer(guild_id)
            self.stop_progress_task(guild_id)

    def cancel_disconnect_timer(self, guild_id: int):
        state = self.get_state(guild_id)
        if state.disconnect_timer is not None:
            # 計時器自己觸發離開時不能取消自己，否則會在真正斷線之前就中止
            if state.disconnect_timer is not asyncio.current_task():
                state.disconnect_timer.cancel()
            state.disconnect_timer = None

    async def start_disconnect_timer(self, ctx: PlayContext):
        guild_id = ctx.guild.id
        self.cancel_disconnect_timer(guild_id)
        async def disconnect_after_delay():
            await asyncio.sleep(IDLE_DISCONNECT_DELAY)
            voice_client = self.bot.get_guild(guild_id).voice_client
            if voice_client and not (voice_client.is_playing() or voice_client.is_paused()):
                await ctx.channel.send("閒置超過 5 分鐘，自動離開頻道。")
                await self.stop_and_leave(ctx)
        self.get_state(guild_id).disconnect_timer = asyncio.create_task(disconnect_after_delay())

    def toggle_loop_mode(self, guild_id: int, mode: LoopMode):
        current_mode = self.get_loop_mode(guild_id)
        self.set_loop_mode(guild_id, LoopMode.NONE if current_mode == mode else mode)
        self.save_session(guild_id)

    def mark_skip(self, guild_id: int):
        """使用者要跳過目前這首；呼叫端接著要 voice_client.stop()。"""
        state = self.get_state(guild_id)
        state.skip_current = state.current_song is not None

    def get_current_position(self, guild_id: int) -> float:
        vc = self.bot.get_guild(guild_id).voice_client
        song = self.get_current_song(guild_id)
        if not vc or not song:
            return 0
        if vc.is_paused():
            return song.paused_position if song.paused_position is not None else song.resume_offset
        if vc.is_playing():
            return (time.time() - song.start_time) + song.resume_offset
        return song.resume_offset

    def start_progress_task(self, guild_id: int):
        state = self.get_state(guild_id)
        if state.progress_task is not None and state.progress_task.is_running(): return
        task = tasks.loop(seconds=10)(self.update_progress)
        state.progress_task = task
        task.start(guild_id)

    def stop_progress_task(self, guild_id: int):
        state = self.get_state(guild_id)
        if state.progress_task is not None:
            state.progress_task.cancel()
            state.progress_task = None

    async def update_progress(self, guild_id: int):
        view = self.get_player_view(guild_id)
        if view:
            position = self.get_current_position(guild_id)
            await view.update_player(position)

    async def ensure_recommendation_seed(self, interaction: discord.Interaction):
        """When recommend mode is enabled and queue is empty, prefetch one recommendation so users can see it right away."""
        guild_id = interaction.guild.id
        if self.get_loop_mode(guild_id) != LoopMode.RECOMMEND: return
        queue = self.get_queue(guild_id)
        if queue: return
        current = self.get_current_song(guild_id)
        if not current: return
        try:
            rec = await self.get_recommendation(current, guild_id, interaction.user.id)
            queue.append(rec)
            self.save_session(guild_id)
            view = self.get_player_view(guild_id)
            if view: await view.update_player(self.get_current_position(guild_id))
        except Exception as e:
            self.logger.warning("ensure_recommendation_seed failed", exc_info=e)
            try:
                await interaction.followup.send(f"推薦歌曲時發生錯誤: {e}", ephemeral=True)
            except Exception as followup_error:
                self.logger.debug("Ignoring cleanup error: %s", followup_error, exc_info=followup_error)

    # --- 核心播放邏輯 (已修正) ---
    async def play_next(self, ctx: PlayContext):
        guild_id = ctx.guild.id
        # 加鎖：確保同一 guild 同時只有一個 play_next 在執行，避免 after_playing
        # 回呼與例外重試（或其他觸發來源）互相搶跑，同時呼叫 voice_client.play()
        # 而炸出 discord.errors.ClientException: Already playing audio。
        async with self._get_play_lock(guild_id):
            await self._play_next_locked(ctx)

    async def _play_next_locked(self, ctx: PlayContext):
        guild_id = ctx.guild.id
        state = self.get_state(guild_id)
        run = state.play_run
        state.last_ctx = ctx
        self.stop_progress_task(guild_id)
        voice_client = ctx.guild.voice_client
        self.debug_log(guild_id, "play_next called: queue=%d loop_mode=%s has_current=%s", len(self.get_queue(guild_id)), self.get_loop_mode(guild_id).name, bool(self.get_current_song(guild_id)))

        # 防護：voice_client 已斷開或不存在
        if not voice_client or not voice_client.is_connected():
            self.logger.warning("play_next: voice_client 不存在或已斷開 (guild %s)，嘗試重新連線", guild_id)
            # 嘗試重新連線到使用者所在的頻道
            try:
                # 找出觸發者目前所在的語音頻道
                member = ctx.guild.get_member(ctx.user.id) if ctx.user else None
                channel = member.voice.channel if member and member.voice else None
                if channel:
                    voice_client = await self.ensure_voice_connection(channel)
                else:
                    await ctx.channel.send("⚠️ 語音連線已中斷，且找不到可重新連線的頻道。")
                    self.set_current_song(guild_id, None)
                    return
            except RuntimeError as e:
                await ctx.channel.send(str(e))
                self.set_current_song(guild_id, None)
                return

        queue = self.get_queue(guild_id)
        loop_mode = self.get_loop_mode(guild_id)
        current_song = self.get_current_song(guild_id)

        skipped, state.skip_current = state.skip_current, False
        if current_song:
            if loop_mode == LoopMode.SONG and not skipped: queue.appendleft(current_song)
            elif loop_mode == LoopMode.QUEUE: queue.append(current_song)

        if not queue:
            if loop_mode == LoopMode.RECOMMEND and current_song:
                await ctx.channel.send("🎶 佇列已空，正在為您推薦下一首歌...")
                try:
                    recommended_song_info = await self.get_recommendation(current_song, guild_id, ctx.user.id)
                    if state.play_run != run:
                        return  # 挑選期間使用者已停止播放
                    queue.append(recommended_song_info)
                    asyncio.create_task(self.play_next(ctx))
                except Exception as e:
                    self.logger.warning("play_next recommendation fallback failed", exc_info=e)
                    await ctx.channel.send(f"推薦歌曲時發生錯誤: {e}")
                return
            self.set_current_song(guild_id, None)
            self.save_session(guild_id)
            player_message = self.get_player_message(guild_id)
            if player_message: await player_message.edit(content="播放佇列已結束。", embed=None, view=None)
            self.set_player_message(guild_id, None)
            self.debug_log(guild_id, "queue ended naturally; sending session summary")
            if ctx.channel:
                await self._send_session_summary(ctx.channel, guild_id)
            await self.start_disconnect_timer(ctx)
            return

        next_song = queue.popleft()

        self.set_current_song(guild_id, next_song)
        self.save_session(guild_id)

        try:
            loop = asyncio.get_event_loop()
            # 使用 YDL_OPTS_STREAM 獲取單一歌曲的串流 URL
            with yt_dlp.YoutubeDL(YDL_OPTS_STREAM) as ydl:
                song_data = await loop.run_in_executor(None, lambda: ydl.extract_info(next_song.url, download=False))

            if state.play_run != run:
                return  # 解析期間使用者已經按了停止

            # 更新歌曲詳細資訊
            next_song.apply_stream_info(song_data)

            next_song.start_time = time.time()
            next_song.resume_offset = 0

            ffmpeg_options = build_ffmpeg_options(next_song.http_headers)
            source = discord.FFmpegPCMAudio(next_song.stream_url, **ffmpeg_options)
            volume_source = discord.PCMVolumeTransformer(source, volume=self.get_volume(guild_id))

            def after_playing(error):
                if error:
                    self.logger.error("[Guild %s] Player after callback error: %s", guild_id, error)
                else:
                    self.debug_log(guild_id, "after callback fired without error")
                asyncio.run_coroutine_threadsafe(
                    self._handle_after_playing(ctx, error, run), self.bot.loop
                )

            voice_client.play(volume_source, after=after_playing)

            database.log_song_play(
                guild_id,
                next_song.requester.id,
                {'url': next_song.url, 'title': next_song.title, 'duration': next_song.duration},
            )
            self.get_state(guild_id).session_songs.append(next_song)

            view = PlayerView(self, ctx)
            self.set_player_view(guild_id, view)
            embed = view.create_embed(next_song)
            # 刪掉舊訊息並重新發送，確保 player embed 永遠在最底部
            old_message = self.get_player_message(guild_id)
            if old_message:
                try:
                    await old_message.delete()
                except (discord.NotFound, discord.HTTPException):
                    pass
            player_message = await ctx.channel.send(embed=embed, view=view)
            self.set_player_message(guild_id, player_message)
            self.start_progress_task(guild_id)

        except discord.errors.ClientException as e:
            # voice_client 狀態已不一致（例如上一個 AudioPlayer 尚未清乾淨就被
            # 要求再 play 一次）。這種情況重試只會不斷 spawn 新的 ffmpeg 行程、
            # 對來源連續轟炸，因此不遞迴呼叫 play_next，只記錄並放棄這一輪，
            # 交由既有的 after_playing 回呼或使用者操作（skip/重新連線）接手。
            self.logger.error("play_next: voice_client 狀態不一致，放棄重試 for %s: %s", next_song.title, e)
            return

        except Exception as e:
            if state.play_run != run:
                return
            self.logger.error("play_next error for %s", next_song.title, exc_info=e)
            err_msg = str(e)
            if '403' in err_msg or 'Forbidden' in err_msg:
                err_msg += (
                    "\n可能原因：來源要求登入憑證或特定請求標頭。"
                    "\n可嘗試設定環境變數 YTDLP_COOKIEFILE 指向瀏覽器匯出的 cookies.txt。"
                )
            await ctx.channel.send(f"播放 **{next_song.title}** 時發生錯誤: {err_msg}")
            await self._retry_after_failure(ctx)

    async def _handle_after_playing(self, ctx: PlayContext, error: Exception | None, run: int | None = None):
        """voice_client.play() 的 after 回呼實際處理邏輯（已跳到 event loop 執行）。
        與 _play_next_locked 的 except 區塊共用同一套節流重試機制
        (_retry_after_failure)，避免 403 等中途串流失敗繞過重試上限/延遲，
        無節制地立即再呼叫 play_next 造成風暴或（在來源被節流卡住時）長時間卡死。"""
        guild_id = ctx.guild.id
        if run is not None and run != self.get_state(guild_id).play_run:
            return  # 使用者已停止播放，這是舊的回呼
        if error:
            failed_song = self.get_current_song(guild_id)
            title = failed_song.title if failed_song else '未知歌曲'
            await ctx.channel.send(f"播放 **{title}** 時中斷: {error}")
            await self._retry_after_failure(ctx)
        else:
            self.get_state(guild_id).consecutive_play_failures = 0
            await self.play_next(ctx)

    async def _retry_after_failure(self, ctx: PlayContext):
        """播放/串流失敗後的節流重試：達到連續失敗上限就停止自動播放，
        否則延遲一段時間後才重試下一首，避免對來源連續轟炸。"""
        guild_id = ctx.guild.id
        state = self.get_state(guild_id)
        state.consecutive_play_failures += 1
        if state.consecutive_play_failures >= MAX_CONSECUTIVE_PLAY_FAILURES:
            state.consecutive_play_failures = 0
            await ctx.channel.send("⚠️ 連續多首歌曲播放失敗，已停止自動播放，請稍後再用 /play 或按鈕重新開始。")
            self.set_current_song(guild_id, None)
            self.save_session(guild_id)
            await send_alert(
                f"伺服器 {ctx.guild.name} 連續 {MAX_CONSECUTIVE_PLAY_FAILURES} 首播放失敗，可能需要更新 yt-dlp。"
            )
            return
        run = state.play_run
        await asyncio.sleep(PLAY_FAILURE_RETRY_DELAY)
        if state.play_run != run:
            return  # 等待期間使用者已停止播放
        asyncio.create_task(self.play_next(ctx))

    # --- 推薦功能 ---
    async def get_recommendation(self, song: Song, guild_id: int, user_id: int) -> Song:
        """推薦下一首歌；挑選規則在 mujica/recommendation.py。"""
        active = [s.url for s in self.get_queue(guild_id)]
        current = self.get_current_song(guild_id)
        if current:
            active.append(current.url)
        pick = await recommend(song, guild_id, user_id, active)
        return Song(url=pick.url, title=pick.title, requester=self.bot.user, rec_source=pick.source)

    # --- /play 指令 (已修正) ---
    @app_commands.command(name="play", description="播放歌曲或播放列表")
    async def play(self, interaction: discord.Interaction, url: str):
        if not interaction.user.voice:
            return await interaction.response.send_message("您需要先加入一個語音頻道！", ephemeral=True)
        
        await interaction.response.defer(ephemeral=True)

        # 使用安全的語音連線流程
        try:
            voice_client = await self.ensure_voice_connection(interaction.user.voice.channel)
        except RuntimeError as e:
            return await interaction.followup.send(str(e), ephemeral=True)

        try:
            # 使用 YDL_OPTS_INFO_EXTRACT 快速掃描，允許播放列表
            with yt_dlp.YoutubeDL(YDL_OPTS_INFO_EXTRACT) as ydl:
                info = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: ydl.extract_info(url, download=False)
                )

            queue = self.get_queue(interaction.guild.id)
            is_playing = voice_client.is_playing() or voice_client.is_paused()

            if 'entries' in info: 
                if not self.is_playlist_enabled(interaction.guild.id):
                    return await interaction.followup.send("❌ 此伺服器目前不允許播放列表。請聯絡管理員使用 `/settings` 來啟用。", ephemeral=True)
                
                songs = []
                for entry in info['entries']:
                    entry_url = entry and (entry.get('webpage_url') or entry.get('url'))
                    if not entry_url: continue
                    if not entry_url.startswith('http'):
                        entry_url = f"https://www.youtube.com/watch?v={entry_url}"
                    songs.append(Song(
                        url=normalize_youtube_url(entry_url),
                        title=entry.get('title') or '未知歌曲',
                        requester=interaction.user,
                    ))
                queue.extend(songs)
                await interaction.followup.send(f"✅ 已將播放列表 **{info.get('title') or '未命名'}** ({len(songs)} 首歌) 加入佇列。", ephemeral=True)
            else:
                song = Song(
                    url=info.get('webpage_url', normalize_youtube_url(url)),
                    title=info.get('title') or '未知歌曲',
                    requester=interaction.user,
                )
                queue.append(song)
                await interaction.followup.send(f"✅ 已將 **{song.title}** 加入佇列。", ephemeral=True)
            
            if not is_playing:
                self.cancel_disconnect_timer(interaction.guild.id)
                await self.play_next(PlayContext.from_interaction(interaction))
            else:
                self.save_session(interaction.guild.id)
                view = self.get_player_view(interaction.guild.id)
                if view: await view.update_player(self.get_current_position(interaction.guild.id))

        except Exception as e:
            self.logger.error("play command error", exc_info=e)
            await interaction.followup.send(f"處理歌曲時發生錯誤: {e}")

    # --- 本次 session 播放摘要 ---
    async def _send_session_summary(self, channel: discord.TextChannel, guild_id: int):
        state = self.get_state(guild_id)
        songs, state.session_songs = state.session_songs, []
        if not songs:
            return
        lines = []
        for i, song in enumerate(songs[:20], 1):
            vid = extract_video_id(song.url)
            link = f"https://youtu.be/{vid}" if vid else song.url
            requester = song.requester
            requester_str = requester.mention if isinstance(requester, (discord.Member, discord.User)) else str(requester)
            lines.append(f"`{i}.` [{truncate(song.title, 80)}]({link}) — {requester_str}")
        if len(songs) > 20:
            lines.append(f"*...還有 {len(songs) - 20} 首未顯示*")
        embed = discord.Embed(
            title=f"🎵 本次播放摘要（共 {len(songs)} 首）",
            description=truncate("\n".join(lines), 4096),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text="點擊歌曲名稱或複製連結即可再次播放")
        await channel.send(embed=embed)

    # --- 其他指令 ---
    async def stop_and_leave(self, ctx: PlayContext):
        guild_id = ctx.guild.id
        self.get_state(guild_id).play_run += 1
        self.cancel_disconnect_timer(guild_id)
        self.stop_progress_task(guild_id)
        voice_client = ctx.guild.voice_client
        self.debug_log(guild_id, "stop_and_leave invoked")
        if voice_client:
            self.get_queue(guild_id).clear()
            self.set_current_song(guild_id, None)
            self.set_loop_mode(guild_id, LoopMode.NONE)
            self.save_session(guild_id)
            try:
                if voice_client.is_playing() or voice_client.is_paused():
                    voice_client.stop()
            except Exception as e:
                self.logger.debug("Ignoring cleanup error: %s", e, exc_info=e)
            player_message = self.get_player_message(guild_id)
            if player_message:
                try: await player_message.delete()
                except discord.NotFound: pass
            self.set_player_message(guild_id, None)
            await self._send_session_summary(ctx.channel, guild_id)
            try:
                await voice_client.disconnect(force=True)
            except Exception as e:
                self.logger.debug("Ignoring cleanup error: %s", e, exc_info=e)

    @app_commands.command(name="music_debug", description="[管理員] 切換音樂系統除錯日誌模式")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def music_debug(self, interaction: discord.Interaction, enabled: bool):
        self.set_debug_mode(interaction.guild.id, enabled)
        await interaction.response.send_message(
            f"🪵 音樂除錯日誌已{'開啟' if enabled else '關閉'}。",
            ephemeral=True
        )

    @music_debug.error
    async def music_debug_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("❌ 您需要擁有「管理伺服器」權限。", ephemeral=True)
        else:
            await interaction.response.send_message(f"發生未知錯誤: {error}", ephemeral=True)

    @app_commands.command(name="leave", description="讓機器人離開語音頻道並清空佇列")
    async def leave(self, interaction: discord.Interaction):
        if not await ensure_can_control(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await self.stop_and_leave(PlayContext.from_interaction(interaction))
        await interaction.followup.send("👋 已離開頻道並清空佇列。", ephemeral=True)

    @app_commands.command(name="sites", description="查看本機器人支援的影音平台")
    async def sites(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🌐 支援的影音平台",
            description="本機器人使用 **yt-dlp**，理論上支援 **1,800+** 個網站。\n以下列出常用平台，直接將網址貼給 `/play` 即可使用。",
            color=discord.Color.blue(),
        )
        embed.add_field(
            name="🎬 影片平台",
            value=(
                "• [YouTube](https://youtube.com)\n"
                "• [YouTube Music](https://music.youtube.com)\n"
                "• [Vimeo](https://vimeo.com)\n"
                "• [Bilibili](https://bilibili.com)\n"
                "• [NicoNico](https://nicovideo.jp)\n"
                "• [TikTok](https://tiktok.com)\n"
                "• [Twitter/X](https://x.com)\n"
                "• [Instagram](https://instagram.com)"
            ),
            inline=True,
        )
        embed.add_field(
            name="🎵 音樂平台",
            value=(
                "• [SoundCloud](https://soundcloud.com)\n"
                "• [Bandcamp](https://bandcamp.com)\n"
                "• [Mixcloud](https://mixcloud.com)\n"
                "• [Audiomack](https://audiomack.com)\n"
                "• [Beatport](https://beatport.com)\n"
                "• [NetEase Music](https://music.163.com)\n"
                "• [QQ Music](https://y.qq.com)\n"
                "• [Yandex Music](https://music.yandex.com)"
            ),
            inline=True,
        )
        embed.add_field(
            name="📻 廣播 / Podcast",
            value=(
                "• [iHeartRadio](https://iheart.com)\n"
                "• [Apple Podcasts](https://podcasts.apple.com)\n"
                "• [ZingMP3](https://zingmp3.vn)"
            ),
            inline=True,
        )
        embed.add_field(
            name="⚠️ 注意事項",
            value=(
                "• **Spotify** 本身不提供音訊串流，無法直接播放\n"
                "• 部分平台需登入或有地區限制\n"
                "• 完整支援列表：[yt-dlp supported sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md)"
            ),
            inline=False,
        )
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="settings", description="[管理員] 開啟機器人設定面板")
    @app_commands.checks.has_permissions(manage_guild=True)
    async def settings(self, interaction: discord.Interaction):
        view = SettingsView(self, interaction.guild.id)
        await interaction.response.send_message("⚙️ 機器人設定面板", view=view, ephemeral=True)

    @settings.error
    async def settings_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.MissingPermissions):
            await interaction.response.send_message("❌ 您需要擁有「管理伺服器」的權限才能使用此指令。", ephemeral=True)
        else:
            await interaction.response.send_message(f"發生未知錯誤: {error}", ephemeral=True)

async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))
