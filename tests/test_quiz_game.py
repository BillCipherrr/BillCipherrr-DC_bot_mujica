import asyncio
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest
from conftest import FakeInteraction, FakeMember, wait_until

import database
from cogs.quiz import QuizCog


def _message(author, text, *, days_ago=0, bot=False, **overrides):
    fields = {
        "author": SimpleNamespace(id=author.id, bot=bot),
        "clean_content": text,
        "created_at": discord.utils.utcnow() - timedelta(days=days_ago),
        "webhook_id": None,
        "type": discord.MessageType.default,
        "jump_url": f"https://discord.com/channels/{author.id}/{text}",
    }
    return SimpleNamespace(**(fields | overrides))


@pytest.fixture
async def cog(fake_bot):
    cog = QuizCog(fake_bot)
    cog.lobby_seconds = cog.question_seconds = 2.0
    cog.reveal_seconds = 0.0
    yield cog
    tasks = [game.task for game in cog.games.values() if game.task]
    await cog.cog_unload()
    await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def host(make_interaction):
    """已開放出題、有三位成員各說過三句話的頻道。"""
    interaction = make_interaction(voice_client=None)
    interaction.user.guild_permissions = discord.Permissions(manage_guild=True)
    database.set_quiz_channel(interaction.guild.id, interaction.channel.id, True)
    for name in ("小明", "小華", "小美"):
        member = FakeMember(name=name)
        interaction.guild.add_member(member)
        interaction.channel.past_messages += [_message(member, f"{name}說的第 {n} 句話") for n in range(3)]
    return interaction


async def start(cog, interaction, questions=3, days=30):
    await QuizCog.start.callback(cog, interaction, questions, days)


async def press(interaction, message, label):
    button = next(b for b in message.view.children if b.label.startswith(label))
    await button.callback(interaction)
    return interaction


def quoted(message):
    return message.embed.description.strip("「」").replace("\\", "")


async def test_full_game_scores_correct_answers_and_links_to_source(cog, host):
    channel = host.channel
    await start(cog, host)
    await wait_until(lambda: channel.sent_messages)
    rival = FakeMember(name="對手")
    lobby = channel.sent_messages[0]
    await press(host.again(), lobby, "加入")
    await press(host.again(rival), lobby, "加入")
    await press(host.again(), lobby, "開始")

    for number in range(1, 4):
        await wait_until(lambda n=number: len(channel.sent_messages) > n)
        message = channel.sent_messages[number]
        answer = quoted(message).split("說的")[0]
        options = [b.label for b in message.view.children]
        right = next(o for o in options if o.endswith(answer))
        wrong = next(o for o in options if o != right)
        await press(host.again(), message, right)
        await press(host.again(rival), message, wrong)
        await wait_until(lambda m=message: m.edits)
        assert message.view is None
        reveal = message.embed.fields
        assert answer in reveal[0].value and "https://discord.com/channels/" in reveal[0].value
        assert host.user.mention in reveal[1].value and rival.mention not in reveal[1].value

    await wait_until(lambda: not cog.games)
    final = channel.sent_messages[-1].embed.description.splitlines()
    assert final[0].startswith(f"🥇 {host.user.mention}")
    assert final[1] == f"🥈 {rival.mention} 0 分"


async def test_channel_must_be_allowed_before_history_is_read(cog, host, monkeypatch):
    database.set_quiz_channel(host.guild.id, host.channel.id, False)
    monkeypatch.setattr(host.channel, "history", lambda **_: pytest.fail("不應該讀取訊息"))
    await start(cog, host)
    assert "還沒有開放" in host.replies[0]
    assert not cog.games


async def test_only_admins_can_allow_a_channel(cog, make_interaction):
    interaction = make_interaction(voice_client=None)
    await QuizCog.setup_channel.callback(cog, interaction, True)
    assert not database.is_quiz_channel(interaction.guild.id, interaction.channel.id)

    interaction.user.guild_permissions = discord.Permissions(manage_guild=True)
    await QuizCog.setup_channel.callback(cog, interaction.again(), True)
    assert database.is_quiz_channel(interaction.guild.id, interaction.channel.id)
    assert not database.is_quiz_channel(interaction.guild.id, interaction.channel.id + 1)
    await QuizCog.setup_channel.callback(cog, interaction.again(), False)
    assert not database.is_quiz_channel(interaction.guild.id, interaction.channel.id)


async def test_missing_bot_permission_is_reported(cog, host):
    host.app_permissions = discord.Permissions(view_channel=True, send_messages=True, embed_links=True)
    await start(cog, host)
    assert "讀取訊息歷史" in host.replies[0]


async def test_opted_out_member_never_appears(cog, host):
    fourth = FakeMember(name="阿強")
    host.guild.add_member(fourth)
    host.channel.past_messages += [_message(fourth, f"阿強說的第 {n} 句話") for n in range(3)]
    await QuizCog.optout.callback(cog, host.again(fourth))
    quiz = await cog._prepare(host.guild, host.channel, 20, 30)
    assert len(quiz) == 9
    assert not any("阿強" in q.options for q in quiz)

    await QuizCog.optin.callback(cog, host.again(fourth))
    assert len(await cog._prepare(host.guild, host.channel, 20, 30)) == 12


async def test_old_bot_webhook_system_and_departed_messages_are_ignored(cog, host):
    member = FakeMember(name="阿強")
    host.guild.add_member(member)
    gone = FakeMember(name="已離開")
    host.channel.past_messages = [
        _message(member, "這是很久以前說的話", days_ago=31),
        *host.channel.past_messages,
        _message(member, "這是機器人說的話", bot=True),
        _message(member, "這是網路鉤子說的話", webhook_id=1),
        _message(member, "這是釘選的系統訊息", type=discord.MessageType.pins_add),
        _message(gone, "這個人已經離開伺服器"),
    ]
    quiz = await cog._prepare(host.guild, host.channel, 20, 30)
    assert len(quiz) == 9
    assert {name for q in quiz for name in q.options} == {"小明", "小華", "小美"}


async def test_not_enough_messages_is_reported_and_allows_a_new_game(cog, host):
    host.channel.past_messages = host.channel.past_messages[:3]  # 只有一個人說過話
    await start(cog, host)
    assert "不夠" in host.replies[-1]
    assert not cog.games


async def test_two_simultaneous_starts_create_one_game(cog, host):
    second = host.again()
    await asyncio.gather(start(cog, host), start(cog, second))
    assert len(cog.games) == 1
    assert "已經有一場" in second.replies[0]


async def test_lobby_without_players_cancels(cog, host):
    cog.lobby_seconds = 0.01
    await start(cog, host)
    await wait_until(lambda: not cog.games)
    assert "沒有人加入" in host.channel.texts[-1]
    assert host.channel.sent_messages[0].view is None


async def test_only_host_can_start_early(cog, host):
    await start(cog, host)
    await wait_until(lambda: host.channel.sent_messages)
    lobby = host.channel.sent_messages[0]
    assert "還沒有人加入" in (await press(host.again(), lobby, "開始")).replies[0]
    other = await press(host.again(FakeMember()), lobby, "開始")
    assert "只有開局的人" in other.replies[0]
    assert len(host.channel.sent_messages) == 1


async def _first_question(cog, host):
    await start(cog, host)
    await wait_until(lambda: host.channel.sent_messages)
    lobby = host.channel.sent_messages[0]
    await press(host.again(), lobby, "加入")
    await press(host.again(FakeMember(name="掛網")), lobby, "加入")  # 不作答，題目才不會提早結束
    await press(host.again(), lobby, "開始")
    await wait_until(lambda: len(host.channel.sent_messages) > 1)
    return host.channel.sent_messages[1]


async def test_only_first_answer_counts(cog, host):
    message = await _first_question(cog, host)
    view = message.view
    first, second = host.again(), host.again()
    await asyncio.gather(press(first, message, "A"), press(second, message, "B"))
    assert "選了 A" in first.replies[0]
    assert "不能更改" in second.replies[0]
    assert view.answers[host.user.id][0] == 0


async def test_late_answer_is_rejected(cog, host):
    cog.question_seconds = 0.05
    message = await _first_question(cog, host)
    view = message.view
    await wait_until(lambda: message.edits)
    late = host.again()
    await view.answer(late, 0)
    assert "已經結束" in late.replies[0]
    assert view.answers == {}


async def test_deleted_question_message_does_not_break_the_game(cog, host):
    message = await _first_question(cog, host)
    message.view.all_answered.set()
    await message.delete()
    await wait_until(lambda: len(host.channel.sent_messages) > 2)
    assert host.channel.sent_messages[2].embed.fields[0].name == "答案"
    assert cog.games


async def test_stop_ends_game_and_removes_buttons(cog, host):
    message = await _first_question(cog, host)
    stranger = FakeInteraction(host.guild, host.channel, FakeMember())
    await QuizCog.stop.callback(cog, stranger)
    assert "只有開局的人" in stranger.replies[0]
    assert cog.games

    await QuizCog.stop.callback(cog, host.again())
    await wait_until(lambda: not cog.games)
    assert message.view is None
    assert len(host.channel.sent_messages) == 2  # 沒有再出下一題


async def test_stop_while_reading_history_cancels(cog, host, monkeypatch):
    reading, resume = asyncio.Event(), asyncio.Event()
    original = cog._read_history

    async def slow(*args):
        reading.set()
        await resume.wait()
        return await original(*args)

    monkeypatch.setattr(cog, "_read_history", slow)
    starting = asyncio.create_task(start(cog, host))
    await reading.wait()
    await QuizCog.stop.callback(cog, host.again())
    resume.set()
    await starting
    assert not cog.games
    assert host.channel.sent_messages == []


async def test_unexpected_error_releases_the_guild(cog, host, monkeypatch):
    async def broken(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(cog, "_ask", broken)
    await start(cog, host)
    await wait_until(lambda: host.channel.sent_messages)
    await press(host.again(), host.channel.sent_messages[0], "加入")
    await press(host.again(), host.channel.sent_messages[0], "開始")
    await wait_until(lambda: not cog.games)
    assert "發生錯誤" in host.channel.texts[-1]


async def test_longest_embeds_fit_discord_limits(cog, host):
    """100 位玩家、最長的題目與名稱也不能超過 Discord 的長度限制。"""
    from conftest import check_message_limits

    from cogs.quiz import QuizGame
    from mujica.quiz import Question

    question = Question("*" * 150, tuple(c * 32 for c in "*_~`"), 0, "https://discord.com/channels/" + "9" * 60)
    winners = {10**18 + n: 1000 for n in range(100)}
    game = QuizGame(host_id=1, players=set(winners), scores=dict(winners))
    check_message_limits(embed=cog._reveal_embed(game, question, winners, 20, 20))
    check_message_limits(embed=cog._final_embed(game))
