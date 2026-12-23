"""問答遊戲的大廳與作答按鈕。"""
import asyncio
import time

import discord

from mujica.quiz import Question
from mujica.urls import truncate

LETTERS = "ABCD"


class LobbyView(discord.ui.View):
    """開局前的大廳：任何人都能加入，只有開局的人可以提早開始。"""

    def __init__(self, host_id: int, players: set[int]):
        super().__init__(timeout=None)  # 時間由遊戲流程控制
        self.host_id = host_id
        self.players = players
        self.ready = asyncio.Event()

    @discord.ui.button(label="加入", emoji="🙋", style=discord.ButtonStyle.success)
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.players.add(interaction.user.id)
        await interaction.response.send_message(f"✅ 已加入，目前 {len(self.players)} 人。", ephemeral=True)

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


class AnswerButton(discord.ui.Button):
    def __init__(self, index: int, option: str):
        super().__init__(label=truncate(f"{LETTERS[index]}. {option}", 80), style=discord.ButtonStyle.primary)
        self.index = index

    async def callback(self, interaction: discord.Interaction):
        await self.view.answer(interaction, self.index)
