"""問答遊戲的大廳與作答按鈕。"""
import asyncio
import time
from collections.abc import Callable
from contextlib import suppress

import discord

from mujica.quiz import Question
from mujica.urls import truncate

LETTERS = "ABCD"


class LobbyView(discord.ui.View):
    """開局前的大廳：任何人都能加入，只有開局的人可以提早開始。"""

    def __init__(self, host_id: int, players: set[int], render: Callable[[], discord.Embed]):
        super().__init__(timeout=None)  # 時間由遊戲流程控制
        self.host_id = host_id
        self.players = players
        self.render = render
        self.ready = asyncio.Event()
        self.message: discord.Message | None = None
        self._shown = 0  # 大廳訊息目前顯示的人數
        self._refreshing = asyncio.Lock()

    async def refresh(self):
        """讓大廳訊息顯示最新人數。依序更新，多人同時加入時才不會被較舊的人數蓋掉。"""
        async with self._refreshing:
            count = len(self.players)
            if self.message is None or count == self._shown:
                return
            with suppress(discord.HTTPException):  # 人數只是顯示用，更新失敗不影響遊戲
                await self.message.edit(embed=self.render())
                self._shown = count

    @discord.ui.button(label="加入", emoji="🙋", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.players.add(interaction.user.id)
        await interaction.response.send_message(f"✅ 已加入，目前 {len(self.players)} 人。", ephemeral=True)
        await self.refresh()

    @discord.ui.button(label="開始", emoji="▶️", style=discord.ButtonStyle.primary)
    async def start(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host_id:
            await interaction.response.send_message("❌ 只有開局的人可以提早開始。", ephemeral=True)
            return
        if not self.players:
            await interaction.response.send_message("❌ 還沒有人加入。", ephemeral=True)
            return
        self.ready.set()
        await interaction.response.defer()


class QuestionView(discord.ui.View):
    """一題的作答按鈕。每人只算第一次作答；沒進大廳的人直接作答也算加入。"""

    def __init__(self, question: Question, players: set[int]):
        super().__init__(timeout=None)  # 時間由遊戲流程控制
        self.players = players
        self.answers: dict[int, tuple[int, float]] = {}  # user_id -> (選項, 花費秒數)
        self.all_answered = asyncio.Event()
        self.closed = False
        self.started_at = time.monotonic()
        for index, option in enumerate(question.options):
            self.add_item(AnswerButton(index, option))

    def restart_clock(self):
        """題目真正送出後才開始計時，網路延遲不算在玩家頭上。"""
        self.started_at = time.monotonic()

    def close(self):
        self.closed = True
        self.stop()

    async def answer(self, interaction: discord.Interaction, index: int):
        user_id = interaction.user.id
        # 判斷與記錄之間不能有 await，否則連點兩下會算成兩次作答
        if self.closed:
            reply = "⌛ 這題已經結束了。"
        elif user_id in self.answers:
            reply = f"❌ 您已經選了 {LETTERS[self.answers[user_id][0]]}，不能更改。"
        else:
            self.answers[user_id] = (index, time.monotonic() - self.started_at)
            self.players.add(user_id)
            if self.players <= self.answers.keys():
                self.all_answered.set()
            reply = f"✅ 您選了 {LETTERS[index]}。"
        await interaction.response.send_message(reply, ephemeral=True)


class RevealView(discord.ui.View):
    """公布答案後的按鈕：AI 出錯時，開局的人或管理員可以讓這題不計分。"""

    def __init__(self, host_id: int, on_void):
        super().__init__(timeout=None)  # 時間由遊戲流程控制
        self.host_id = host_id
        self.on_void = on_void
        self.voided = False

    @discord.ui.button(label="題目有誤，不計分", emoji="🚩", style=discord.ButtonStyle.secondary)
    async def void(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.host_id and not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ 只有開局的人或管理員可以取消這題的分數。", ephemeral=True)
            return
        if self.voided or self.is_finished():
            await interaction.response.send_message("⌛ 這題已經處理完了。", ephemeral=True)
            return
        self.voided = True  # 必須在 await 之前設定，否則連點兩下會扣兩次分數
        self.stop()
        await interaction.response.edit_message(embed=self.on_void(), view=None)


class AnswerButton(discord.ui.Button):
    def __init__(self, index: int, option: str):
        super().__init__(label=truncate(f"{LETTERS[index]}. {option}", 80), style=discord.ButtonStyle.primary)
        self.index = index

    async def callback(self, interaction: discord.Interaction):
        await self.view.answer(interaction, self.index)
