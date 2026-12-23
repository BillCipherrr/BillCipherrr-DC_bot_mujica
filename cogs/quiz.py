"""問答遊戲：用頻道的歷史訊息出「這句話是誰說的」。

訊息只在開局時讀進記憶體，遊戲結束就丟棄，不寫入資料庫或日誌。
"""
import asyncio
import logging
import random
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import timedelta

import discord
from discord import app_commands
from discord.ext import commands

import database
from mujica.quiz import (
    MIN_AUTHORS,
    ChatMessage,
    Question,
    answer_score,
    build_who_said,
    ranking,
    usable_messages,
)
from views.quiz_view import LETTERS, LobbyView, QuestionView

HISTORY_LIMIT = 2000
MAX_MEMBERS = 100  # Discord 一次最多查詢 100 位成員
MIN_QUESTIONS = 3
MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
NO_MENTIONS = discord.AllowedMentions.none()


@dataclass
class QuizGame:
    """一個伺服器進行中的遊戲。"""

    host_id: int
    players: set[int] = field(default_factory=set)
    scores: dict[int, int] = field(default_factory=dict)
    stopped: bool = False
    task: asyncio.Task | None = None  # 準備題目時還沒有 task
    view: discord.ui.View | None = None
    message: discord.Message | None = None


class QuizCog(commands.Cog):
    lobby_seconds = 30.0
    question_seconds = 20.0
    reveal_seconds = 7.0

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.games: dict[int, QuizGame] = {}
        self.rng = random.Random()
        self.logger = logging.getLogger(__name__)

    async def cog_unload(self):
        for game in list(self.games.values()):
            game.stopped = True
            if game.task:
                game.task.cancel()

    quiz_group = app_commands.Group(name="quiz", description="用頻道對話玩問答遊戲", guild_only=True)

    # --- 指令 ---

    @quiz_group.command(name="setup", description="[管理員] 允許或禁止用目前頻道的對話出題")
    @app_commands.describe(enabled="是否允許讀取這個頻道的歷史訊息來出題")
    async def setup_channel(self, interaction: discord.Interaction, enabled: bool):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ 您需要擁有「管理伺服器」的權限才能進行此操作。", ephemeral=True)
            return
        database.set_quiz_channel(interaction.guild.id, interaction.channel.id, enabled)
        if enabled:
            text = (
                "✅ 已開放這個頻道玩問答遊戲，使用 `/quiz start` 開局。\n"
                "開局時機器人會讀取這個頻道的歷史訊息來出題，不會保存內容。"
                "不想被出題的成員可以使用 `/quiz optout`。"
            )
        else:
            text = "✅ 已關閉這個頻道的問答遊戲，之後不會再讀取這裡的訊息。"
        await interaction.response.send_message(text)

    @quiz_group.command(name="optout", description="不要用我說過的話出題（所有伺服器都適用）")
    async def optout(self, interaction: discord.Interaction):
        database.set_quiz_optout(interaction.user.id, True)
        await interaction.response.send_message(
            "✅ 從下一場開始，不會再用您的訊息出題，您也不會出現在選項裡。您仍然可以參加遊戲。\n"
            "想恢復時請使用 `/quiz optin`。",
            ephemeral=True,
        )

    @quiz_group.command(name="optin", description="恢復讓我說過的話可以出題")
    async def optin(self, interaction: discord.Interaction):
        database.set_quiz_optout(interaction.user.id, False)
        await interaction.response.send_message("✅ 從下一場開始，您的訊息可以用來出題。", ephemeral=True)

    @quiz_group.command(name="start", description="用這個頻道的對話開一場「這句話是誰說的」")
    @app_commands.describe(questions="題數（預設 10）", days="使用最近幾天的對話（預設 30）")
    async def start(
        self,
        interaction: discord.Interaction,
        questions: app_commands.Range[int, MIN_QUESTIONS, 20] = 10,
        days: app_commands.Range[int, 1, 365] = 30,
    ):
        guild, channel = interaction.guild, interaction.channel
        if not database.is_quiz_channel(guild.id, channel.id):
            await interaction.response.send_message(
                "❌ 這個頻道還沒有開放問答遊戲，請管理員在這裡使用 `/quiz setup`。", ephemeral=True
            )
            return
        missing = self._missing_permissions(interaction.app_permissions, channel)
        if missing:
            await interaction.response.send_message(f"❌ 機器人在這個頻道缺少權限：{'、'.join(missing)}。", ephemeral=True)
            return
        if guild.id in self.games:
            await interaction.response.send_message("❌ 這個伺服器已經有一場遊戲在進行。", ephemeral=True)
            return

        # 檢查與登記之間不能有 await，否則兩個人可以同時開局
        game = self.games[guild.id] = QuizGame(host_id=interaction.user.id)
        try:
            await interaction.response.defer(ephemeral=True)
            quiz = await self._prepare(guild, channel, questions, days)
            if game.stopped:
                await interaction.followup.send("⏹️ 遊戲已取消。", ephemeral=True)
                return
            if len(quiz) < MIN_QUESTIONS:
                await interaction.followup.send(
                    f"❌ 最近 {days} 天可以出題的對話不夠，至少要有 {MIN_AUTHORS} 位成員說過話。"
                    "可以把 `days` 調大再試一次。",
                    ephemeral=True,
                )
                return
            await interaction.followup.send(f"✅ 已準備好 {len(quiz)} 題。", ephemeral=True)
            if not game.stopped:
                game.task = asyncio.create_task(self._run(guild.id, channel, game, quiz, days))
        except discord.HTTPException as e:
            self.logger.error("問答遊戲準備失敗", exc_info=e)
            if interaction.response.is_done():
                await interaction.followup.send("❌ 讀取訊息失敗，請稍後再試。", ephemeral=True)
        finally:
            if game.task is None:
                self._forget(guild.id, game)

    @quiz_group.command(name="stop", description="結束進行中的問答遊戲")
    async def stop(self, interaction: discord.Interaction):
        game = self.games.get(interaction.guild.id)
        if game is None:
            await interaction.response.send_message("❌ 目前沒有進行中的遊戲。", ephemeral=True)
            return
        if interaction.user.id != game.host_id and not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ 只有開局的人或管理員可以結束遊戲。", ephemeral=True)
            return
        game.stopped = True
        if game.task:
            game.task.cancel()
        await interaction.response.send_message("⏹️ 問答遊戲已結束。")

    # --- 準備題目 ---

    @staticmethod
    def _missing_permissions(permissions: discord.Permissions, channel) -> list[str]:
        in_thread = isinstance(channel, discord.Thread)
        required = {
            "檢視頻道": permissions.view_channel,
            "讀取訊息歷史": permissions.read_message_history,
            "發送訊息": permissions.send_messages_in_threads if in_thread else permissions.send_messages,
            "嵌入連結": permissions.embed_links,
        }
        return [name for name, allowed in required.items() if not allowed]

    async def _prepare(self, guild: discord.Guild, channel, count: int, days: int) -> list[Question]:
        opted_out = database.get_quiz_optouts()
        messages = usable_messages(await self._read_history(channel, days), opted_out)
        authors = [user_id for user_id, _ in Counter(m.author_id for m in messages).most_common(MAX_MEMBERS)]
        if len(authors) < MIN_AUTHORS:
            return []
        try:
            # 只用還在伺服器裡的人出題，順便取得伺服器暱稱
            members = await guild.query_members(user_ids=authors, limit=MAX_MEMBERS, cache=False)
        except asyncio.TimeoutError:
            self.logger.warning("查詢成員逾時（guild %s）", guild.id)
            return []
        names = {member.id: member.display_name for member in members}
        return build_who_said(messages, names, count, self.rng)

    @staticmethod
    async def _read_history(channel, days: int) -> list[ChatMessage]:
        cutoff = discord.utils.utcnow() - timedelta(days=days)
        messages = []
        async for message in channel.history(limit=HISTORY_LIMIT):  # 由新到舊
            if message.created_at < cutoff:
                break
            if message.author.bot or message.webhook_id or message.type not in (
                discord.MessageType.default, discord.MessageType.reply
            ):
                continue
            messages.append(ChatMessage(message.author.id, message.clean_content, message.jump_url))
        return messages

    # --- 遊戲流程 ---

    async def _run(self, guild_id: int, channel, game: QuizGame, quiz: list[Question], days: int):
        try:
            if not await self._lobby(channel, game, len(quiz), days):
                return
            for number, question in enumerate(quiz, start=1):
                await self._ask(channel, game, question, number, len(quiz))
                await asyncio.sleep(self.reveal_seconds)
            await channel.send(embed=self._final_embed(game), allowed_mentions=NO_MENTIONS)
        except asyncio.CancelledError:
            await self._remove_buttons(game)
            raise
        except Exception as e:
            self.logger.error("問答遊戲中斷", exc_info=e)
            await self._remove_buttons(game)
            with suppress(discord.HTTPException):
                await channel.send("❌ 問答遊戲發生錯誤，已結束。")
        finally:
            self._forget(guild_id, game)

    def _forget(self, guild_id: int, game: QuizGame):
        if self.games.get(guild_id) is game:
            del self.games[guild_id]

    async def _remove_buttons(self, game: QuizGame):
        """遊戲中途結束時，把還能按的按鈕拿掉。"""
        if game.view:
            game.view.stop()
        if game.message:
            with suppress(discord.HTTPException):
                await game.message.edit(view=None)

    async def _lobby(self, channel, game: QuizGame, count: int, days: int) -> bool:
        """等玩家加入；沒有人加入時回傳 False。"""
        view = game.view = LobbyView(game.host_id, game.players)
        embed = discord.Embed(
            title="🎮 這句話是誰說的？",
            description=(
                f"共 {count} 題，每題 {self.question_seconds:.0f} 秒，答得越快分數越高。\n"
                f"題目來自這個頻道最近 {days} 天的對話。\n\n"
                f"按「加入」參加，{self.lobby_seconds:.0f} 秒後開始。"
            ),
            color=discord.Color.blurple(),
        )
        embed.set_footer(text="不想被出題？使用 /quiz optout")
        game.message = await channel.send(embed=embed, view=view)
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(view.ready.wait(), self.lobby_seconds)
        await self._remove_buttons(game)
        if not game.players:
            await channel.send("沒有人加入，問答遊戲已取消。")
            return False
        return True

    async def _ask(self, channel, game: QuizGame, question: Question, number: int, total: int):
        view = game.view = QuestionView(question, game.players)
        embed = self._question_embed(question, number, total)
        embed.set_footer(text=f"{self.question_seconds:.0f} 秒內作答，只算第一次選擇")
        game.message = await channel.send(embed=embed, view=view)
        view.restart_clock()
        with suppress(asyncio.TimeoutError):
            await asyncio.wait_for(view.all_answered.wait(), self.question_seconds)
        view.close()

        winners = {}
        for user_id, (choice, elapsed) in view.answers.items():
            if choice == question.answer:
                winners[user_id] = answer_score(elapsed, self.question_seconds)
                game.scores[user_id] = game.scores.get(user_id, 0) + winners[user_id]

        embed = self._reveal_embed(game, question, winners, number, total)
        try:
            await game.message.edit(embed=embed, view=None)
        except discord.NotFound:  # 題目訊息被刪掉了
            game.message = await channel.send(embed=embed, allowed_mentions=NO_MENTIONS)

    @staticmethod
    def _question_embed(question: Question, number: int, total: int) -> discord.Embed:
        return discord.Embed(
            title=f"第 {number}／{total} 題：這句話是誰說的？",
            description=f"「{discord.utils.escape_markdown(question.text)}」",
            color=discord.Color.blurple(),
        )

    def _reveal_embed(
        self, game: QuizGame, question: Question, winners: dict[int, int], number: int, total: int
    ) -> discord.Embed:
        embed = self._question_embed(question, number, total)
        embed.color = discord.Color.green()
        name = discord.utils.escape_markdown(question.options[question.answer])
        embed.add_field(
            name="答案",
            value=f"**{LETTERS[question.answer]}. {name}**\n[回去看當時的對話]({question.source_url})",
            inline=False,
        )
        fastest = sorted(winners.items(), key=lambda item: -item[1])
        correct = "\n".join(f"<@{user_id}> +{score}" for user_id, score in fastest[:10]) or "沒有人答對"
        if len(fastest) > 10:
            correct += f"\n…還有 {len(fastest) - 10} 人"
        embed.add_field(name=f"答對 {len(fastest)} 人", value=correct, inline=True)
        embed.add_field(name="目前排名", value=self._scoreboard(game, 5), inline=True)
        return embed

    def _final_embed(self, game: QuizGame) -> discord.Embed:
        return discord.Embed(title="🏆 最終排名", description=self._scoreboard(game, 10), color=discord.Color.gold())

    @staticmethod
    def _scoreboard(game: QuizGame, limit: int) -> str:
        scores = {user_id: game.scores.get(user_id, 0) for user_id in game.players}
        lines = [
            f"{MEDALS.get(rank, f'{rank}.')} <@{user_id}> {score} 分"
            for rank, user_id, score in ranking(scores)[:limit]
        ]
        return "\n".join(lines) or "還沒有人得分"


async def setup(bot: commands.Bot):
    await bot.add_cog(QuizCog(bot))
