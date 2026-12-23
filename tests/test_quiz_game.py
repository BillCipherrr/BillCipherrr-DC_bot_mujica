import asyncio
import time
from datetime import timedelta
from types import SimpleNamespace

import discord
import pytest
from conftest import FakeInteraction, FakeMember, next_id, wait_until

import cogs.quiz as quiz_module
import database
from cogs.quiz import DAILY_GAMES, QuizCog, QuizError
from services.llm import LLMError, LLMResult


def _message(author, text, *, days_ago=0, bot=False, **overrides):
    message_id = next_id()
    fields = {
        "id": message_id,
        "author": SimpleNamespace(id=author.id, bot=bot),
        "content": text,
        "created_at": discord.utils.utcnow() - timedelta(days=days_ago),
        "webhook_id": None,
        "type": discord.MessageType.default,
        "jump_url": f"https://discord.com/channels/1/2/{message_id}",
        "reference": None,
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
    """已開放出題、三位成員各說過十句話的頻道。"""
    interaction = make_interaction(voice_client=None)
    interaction.user.guild_permissions = discord.Permissions(manage_guild=True)
    database.set_quiz_channel(interaction.guild.id, interaction.channel.id, True)
    for name in ("小明", "小華", "小美"):
        member = FakeMember(name=name)
        interaction.guild.add_member(member)
        interaction.channel.past_messages += [_message(member, f"第 {n} 件{name}的趣事") for n in range(10)]
    return interaction


@pytest.fixture(autouse=True)
def ai(monkeypatch):
    """模型的替身：每題的正解都是「正解 N」，來源是第 N 則訊息。"""
    fake = SimpleNamespace(prompts=[], error=None, data=None)

    async def generate(system, prompt, schema):
        await asyncio.sleep(0)
        fake.prompts.append(prompt)
        if fake.error:
            raise fake.error
        lines = [line for line in prompt.splitlines() if line.startswith("#")]
        items = [{
            "question": f"USER1 的第 {n} 個問題？", "correct_option": f"正解 {n}",
            "wrong_options": ["錯一", "錯二", "錯三"], "explanation": "說明",
            "source_id": n, "source_quote": line.split(": ", 1)[1],
        } for n, line in enumerate(lines, start=1)]
        return LLMResult(fake.data or {"questions": items}, 0.1)

    monkeypatch.setenv("GEMINI_API_KEY", "key")
    monkeypatch.setattr(quiz_module, "generate_json", generate)
    return fake


async def start(cog, interaction, questions=3, days=30):
    await QuizCog.start.callback(cog, interaction, questions, days)


async def press(interaction, message, label):
    button = next(b for b in message.view.children if b.label.startswith(label))
    await button.callback(interaction)
    return interaction


def _labels(message):
    """回傳 (正解, 一個錯誤選項) 的按鈕文字。"""
    labels = [b.label for b in message.view.children]
    right = next(o for o in labels if "正解" in o)
    return right, next(o for o in labels if o != right)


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
        assert "來源" not in [f.name for f in message.embed.fields]
        right, wrong = _labels(message)
        await press(host.again(), message, right)
        await press(host.again(rival), message, wrong)
        await wait_until(lambda m=message: m.edits)
        answer, source, correct, _ = message.embed.fields
        assert f"正解 {number}" in answer.value
        original = channel.past_messages[number - 1]
        assert original.content in source.value and original.jump_url in source.value
        assert host.user.mention in correct.value and rival.mention not in correct.value

    await wait_until(lambda: not cog.games)
    assert all(m.view is None for m in channel.sent_messages)
    final = channel.sent_messages[-1].embed.description.splitlines()
    assert final[0].startswith(f"🥇 {host.user.mention}")
    assert final[1] == f"🥈 {rival.mention} 0 分"


async def test_channel_must_be_allowed_before_history_is_read(cog, host, monkeypatch):
    database.set_quiz_channel(host.guild.id, host.channel.id, False)
    monkeypatch.setattr(host.channel, "history", lambda **_: pytest.fail("不應該讀取訊息"))
    await start(cog, host)
    assert "還沒有開放" in host.replies[0]
    monkeypatch.delenv("GEMINI_API_KEY")
    database.set_quiz_channel(host.guild.id, host.channel.id, True)
    retry = host.again()
    await start(cog, retry)
    assert "GEMINI_API_KEY" in retry.replies[0]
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


async def test_opted_out_member_is_never_sent_to_the_ai(cog, host, ai):
    fourth = FakeMember(name="阿強")
    host.guild.add_member(fourth)
    host.channel.past_messages.append(_message(fourth, "不要傳出去的話"))
    await QuizCog.optout.callback(cog, host.again(fourth))
    await cog._prepare(host.guild, host.channel, 5, 30)
    assert "不要傳出去" not in ai.prompts[0]

    await QuizCog.optin.callback(cog, host.again(fourth))
    await cog._prepare(host.guild, host.channel, 5, 30)
    assert "不要傳出去" in ai.prompts[1]


async def test_old_bot_webhook_system_and_departed_messages_are_ignored(cog, host, ai):
    member = FakeMember(name="阿強")
    host.guild.add_member(member)
    host.channel.past_messages = [
        _message(member, "排除：很久以前", days_ago=31),
        *host.channel.past_messages,
        _message(member, "排除：機器人", bot=True),
        _message(member, "排除：網路鉤子", webhook_id=1),
        _message(member, "排除：系統訊息", type=discord.MessageType.pins_add),
        _message(FakeMember(name="已離開"), "排除：已離開的人"),
    ]
    await cog._prepare(host.guild, host.channel, 5, 30)
    assert "排除" not in ai.prompts[0]
    assert "#30 " in ai.prompts[0]


async def test_busy_channel_still_covers_the_whole_period(cog, host):
    """一年內的訊息遠超過讀取上限時，仍要讀到最早的時段，而且不重複。"""
    member = FakeMember(name="阿強")
    host.channel.past_messages = [
        _message(member, "太舊", days_ago=366),
        *(_message(member, f"第 {n} 則", days_ago=364 * (1 - n / 6000)) for n in range(6000)),
    ]
    messages = await cog._read_history(host.channel, 365)
    ages = [(discord.utils.utcnow() - m.created_at).days for m in messages]
    assert max(ages) > 340 and "太舊" not in [m.text for m in messages]
    assert all(any(low <= age < low + 30 for age in ages) for low in range(0, 360, 30))
    assert len({m.id for m in messages}) == len(messages) <= 4000


async def test_not_enough_messages_skips_the_ai_and_allows_a_new_game(cog, host, ai):
    host.channel.past_messages = host.channel.past_messages[:29]
    await start(cog, host)
    assert "不夠" in host.replies[-1]
    assert not cog.games and not ai.prompts


async def test_ai_failure_is_reported_and_its_cost_recorded(cog, host, ai):
    ai.error = LLMError("AI 出題逾時，請稍後再試。", 0.05)
    await start(cog, host)
    assert "逾時" in host.replies[-1]
    assert not cog.games
    assert database.get_quiz_cost(0) == pytest.approx(0.05)


async def test_too_few_verified_questions_is_reported(cog, host, ai):
    ai.data = {"questions": []}
    await start(cog, host)
    assert "出不了足夠" in host.replies[-1]
    assert not cog.games


async def test_daily_limit_applies_per_guild(cog, host, ai):
    for _ in range(DAILY_GAMES):
        database.log_quiz_usage(host.guild.id + 1, 0.01)
    await cog._prepare(host.guild, host.channel, 5, 30)  # 其他伺服器的場次不影響
    for _ in range(DAILY_GAMES - 1):
        database.log_quiz_usage(host.guild.id, 0.01)
    with pytest.raises(QuizError, match="24 小時"):
        await cog._prepare(host.guild, host.channel, 5, 30)
    assert len(ai.prompts) == 1


async def test_monthly_budget_covers_all_guilds_and_resets(cog, host, ai, monkeypatch):
    database.log_quiz_usage(host.guild.id + 1, 7.95)
    await cog._prepare(host.guild, host.channel, 5, 30)  # 這次花 0.1，超過 8 美元
    with pytest.raises(QuizError, match="本月"):
        await cog._prepare(host.guild, host.channel, 5, 30)
    monkeypatch.setenv("QUIZ_MONTHLY_BUDGET_USD", "9")
    await cog._prepare(host.guild, host.channel, 5, 30)
    monkeypatch.setenv("QUIZ_MONTHLY_BUDGET_USD", "不是數字")
    with pytest.raises(QuizError, match="本月"):
        await cog._prepare(host.guild, host.channel, 5, 30)
    database._execute("UPDATE quiz_usage SET created_at = ?", (int(time.time()) - 32 * 86400,))
    await cog._prepare(host.guild, host.channel, 5, 30)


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


async def test_lobby_shows_the_player_count_live(cog, host):
    await start(cog, host)
    await wait_until(lambda: host.channel.sent_messages)
    lobby = host.channel.sent_messages[0]
    assert lobby.embed.fields[0].value == "0 人"
    await press(host.again(), lobby, "加入")
    assert lobby.embed.fields[0].value == "1 人"
    await press(host.again(), lobby, "加入")  # 重複按不會多算
    assert lobby.embed.fields[0].value == "1 人"

    await asyncio.gather(*(press(host.again(FakeMember()), lobby, "加入") for _ in range(5)))
    assert lobby.embed.fields[0].value == "6 人"
    assert lobby.view is not None  # 更新人數不能把按鈕弄丟


async def test_joining_still_works_when_the_lobby_message_is_deleted(cog, host):
    await start(cog, host)
    await wait_until(lambda: host.channel.sent_messages)
    lobby = host.channel.sent_messages[0]
    await lobby.delete()
    assert "已加入" in (await press(host.again(), lobby, "加入")).replies[0]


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


async def test_host_can_void_a_wrong_question_once(cog, host):
    cog.reveal_seconds = 5.0
    message = await _first_question(cog, host)
    await press(host.again(), message, _labels(message)[0])
    message.view.all_answered.set()
    await wait_until(lambda: message.edits)
    game = cog.games[host.guild.id]
    assert game.scores[host.user.id] > 0

    stranger = await press(host.again(FakeMember()), message, "題目有誤")
    assert "只有開局的人" in stranger.replies[0]
    first, second = host.again(), host.again()
    await asyncio.gather(press(first, message, "題目有誤"), press(second, message, "題目有誤"))
    assert game.scores[host.user.id] == 0
    assert "不計分" in first.response.edited[0]["embed"].footer.text
    assert "已經處理完" in second.replies[0]


async def test_longest_embeds_fit_discord_limits(cog, host):
    """100 位玩家、最長的題目與名稱也不能超過 Discord 的長度限制。"""
    from conftest import check_message_limits

    from cogs.quiz import QuizGame
    from mujica.quiz import Question

    question = Question(
        text="*" * 300, options=tuple(c * 75 for c in "*_~`"), answer=0, explanation="*" * 300,
        source_author="*" * 32, source_text="*" * 5000, source_url="https://discord.com/channels/" + "9" * 60,
    )
    winners = {10**18 + n: 1000 for n in range(100)}
    game = QuizGame(host_id=1, players=set(winners), scores=dict(winners))
    check_message_limits(embed=cog._reveal_embed(game, question, winners, 20, 20))
    check_message_limits(embed=cog._final_embed(game))
