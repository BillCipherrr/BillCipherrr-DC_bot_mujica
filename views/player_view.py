import random
import time

import discord

from mujica.context import PlayContext
from mujica.state import LoopMode  # 其他模組仍從這裡 import LoopMode
from mujica.urls import truncate
from services.voice import ensure_can_control


class PlayerView(discord.ui.View):
    def __init__(self, music_cog, ctx: PlayContext):
        super().__init__(timeout=None)
        self.music_cog = music_cog
        self.ctx = ctx
        self.update_buttons()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await ensure_can_control(interaction)

    def update_buttons(self):
        guild_id = self.ctx.guild.id
        mode = self.music_cog.get_loop_mode(guild_id)
        vc = self.ctx.guild.voice_client

        if vc and vc.is_paused():
            self.pause_resume_button.label = "Play"
            self.pause_resume_button.emoji = "▶️"
            self.pause_resume_button.style = discord.ButtonStyle.success
        else:
            self.pause_resume_button.label = "Pause"
            self.pause_resume_button.emoji = "⏸️"
            self.pause_resume_button.style = discord.ButtonStyle.secondary

        self.loop_one_button.style = discord.ButtonStyle.secondary
        self.loop_queue_button.style = discord.ButtonStyle.secondary
        self.shuffle_button.style = discord.ButtonStyle.secondary
        self.recommend_button.style = discord.ButtonStyle.secondary
        if mode == LoopMode.SONG: self.loop_one_button.style = discord.ButtonStyle.primary
        elif mode == LoopMode.QUEUE: self.loop_queue_button.style = discord.ButtonStyle.primary
        elif mode == LoopMode.SHUFFLE: self.shuffle_button.style = discord.ButtonStyle.primary
        elif mode == LoopMode.RECOMMEND: self.recommend_button.style = discord.ButtonStyle.primary

    def create_progress_bar(self, current, total):
        if total == 0: return "--:-- / --:--", "`[--------------------]`"
        current_str = f"{int(current // 60):02d}:{int(current % 60):02d}"
        total_str = f"{int(total // 60):02d}:{int(total % 60):02d}"
        percentage = min(20, int((current / total) * 20))
        bar = '─' * percentage + '🔘' + '─' * (20 - percentage)
        return f"{current_str} / {total_str}", f"`[{bar}]`"

    def create_embed(self, song_info, current_position=0):
        title = truncate(song_info.title, 256)
        url = song_info.url
        thumbnail = song_info.thumbnail
        requester = song_info.requester
        duration = song_info.duration
        uploader = song_info.uploader
        view_count = song_info.view_count

        embed = discord.Embed(title=title, url=url, color=discord.Color.green())
        if thumbnail: embed.set_image(url=thumbnail)
        embed.set_author(name=truncate(uploader, 256))
        embed.add_field(name="點播者", value=requester.mention, inline=True)
        embed.add_field(name="觀看次數", value=f"{view_count:,}", inline=True)
        time_str, bar_str = self.create_progress_bar(current_position, duration)
        embed.add_field(name="\n進度", value=f"{bar_str}\n{time_str}", inline=False)

        # --- 核心修改：加入待播清單欄位 ---
        queue = self.music_cog.get_queue(self.ctx.guild.id)
        if queue:
            queue_list = ""
            for i, song in enumerate(list(queue)[:5]): # 最多顯示 5 首
                queue_list += f"`{i+1}.` {truncate(song.title, 100)}\n"
            if len(queue) > 5:
                queue_list += f"\n...還有 {len(queue) - 5} 首歌"
            embed.add_field(name="🎶 待播清單", value=queue_list, inline=False)
        # ----------------------------------

        mode = self.music_cog.get_loop_mode(self.ctx.guild.id)
        embed.set_footer(text=f"播放模式: {mode.name}")
        return embed

    async def update_player(self, current_position=0):
        guild_id = self.ctx.guild.id
        player_message = self.music_cog.get_player_message(guild_id)
        current_song = self.music_cog.get_current_song(guild_id)
        if not player_message or not current_song: return

        self.update_buttons()
        embed = self.create_embed(current_song, current_position)
        try:
            await player_message.edit(embed=embed, view=self)
        except discord.HTTPException as e:
            print(f"編輯播放器訊息失敗: {e}")
            self.music_cog.stop_progress_task(guild_id)

    # --- 按鈕定義 (維持不變) ---
    @discord.ui.button(emoji="⏯️", label="Pause", style=discord.ButtonStyle.secondary)
    async def pause_resume_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()  # 必須在 3 秒內回應，先於任何網路呼叫
        vc = interaction.guild.voice_client
        guild_id = interaction.guild.id
        current_song = self.music_cog.get_current_song(guild_id)

        if vc and vc.is_playing():
            if current_song:
                current_song.paused_position = self.music_cog.get_current_position(guild_id)
                self.music_cog.debug_log(guild_id, "pause pressed at position=%.2f", current_song.paused_position)
            vc.pause()
            await self.music_cog.start_disconnect_timer(PlayContext.from_interaction(interaction))
        elif vc and vc.is_paused():
            if current_song:
                paused_position = current_song.paused_position if current_song.paused_position is not None else current_song.resume_offset
                current_song.resume_offset = paused_position
                current_song.start_time = time.time()
                current_song.paused_position = None
                self.music_cog.debug_log(guild_id, "resume pressed from position=%.2f", paused_position)
            vc.resume()
            self.music_cog.cancel_disconnect_timer(guild_id)

        await self.update_player(self.music_cog.get_current_position(guild_id))

    @discord.ui.button(emoji="⏭️", label="Skip", style=discord.ButtonStyle.secondary)
    async def skip_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            self.music_cog.mark_skip(interaction.guild.id)
            vc.stop()
        await interaction.response.send_message("⏭️ 已跳過", ephemeral=True)

    @discord.ui.button(emoji="🔁", label="Loop Song", style=discord.ButtonStyle.secondary)
    async def loop_one_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()  # 必須在 3 秒內回應，先於任何網路呼叫
        self.music_cog.toggle_loop_mode(interaction.guild.id, LoopMode.SONG)
        await self.update_player(self.music_cog.get_current_position(interaction.guild.id))

    @discord.ui.button(emoji="🔂", label="Loop Queue", style=discord.ButtonStyle.secondary)
    async def loop_queue_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()  # 必須在 3 秒內回應，先於任何網路呼叫
        self.music_cog.toggle_loop_mode(interaction.guild.id, LoopMode.QUEUE)
        await self.update_player(self.music_cog.get_current_position(interaction.guild.id))

    @discord.ui.button(emoji="🔀", label="Shuffle", style=discord.ButtonStyle.secondary)
    async def shuffle_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        guild_id = interaction.guild.id
        self.music_cog.toggle_loop_mode(guild_id, LoopMode.SHUFFLE)

        if self.music_cog.get_loop_mode(guild_id) == LoopMode.SHUFFLE:
            queue = self.music_cog.get_queue(guild_id)
            if len(queue) > 1:
                shuffled = list(queue)
                random.shuffle(shuffled)
                queue.clear()
                queue.extend(shuffled)
                self.music_cog.save_session(guild_id)
                self.music_cog.debug_log(guild_id, "shuffle button reshuffled queue_len=%d", len(queue))
            else:
                self.music_cog.debug_log(guild_id, "shuffle enabled but queue_len=%d; no reshuffle", len(queue))
        else:
            self.music_cog.debug_log(guild_id, "shuffle disabled")

        await self.update_player(self.music_cog.get_current_position(interaction.guild.id))

    @discord.ui.button(emoji="💡", label="Recommend", style=discord.ButtonStyle.secondary)
    async def recommend_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()  # 必須在任何 async 工作前先 defer，避免 3 秒逾時
        self.music_cog.toggle_loop_mode(interaction.guild.id, LoopMode.RECOMMEND)
        await self.music_cog.ensure_recommendation_seed(interaction)
        await self.update_player(self.music_cog.get_current_position(interaction.guild.id))

    @discord.ui.button(emoji="⏹️", label="Stop", style=discord.ButtonStyle.danger)
    async def stop_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await self.music_cog.stop_and_leave(PlayContext.from_interaction(interaction))
        await interaction.followup.send("⏹️ 播放已停止", ephemeral=True)
