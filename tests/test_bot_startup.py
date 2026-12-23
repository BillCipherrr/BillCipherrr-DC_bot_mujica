import asyncio
import importlib
from types import SimpleNamespace

import aiohttp
import discord
import pytest


@pytest.fixture
def bot_module(monkeypatch):
    monkeypatch.setenv("DISCORD_TOKEN", "test-token")
    # 開發者電腦上的 .env 不能影響測試
    monkeypatch.setattr("dotenv.load_dotenv", lambda *a, **k: False)
    monkeypatch.setattr(discord.opus, "is_loaded", lambda: True)
    return importlib.reload(importlib.import_module("bot"))


def test_missing_token_stops_startup(bot_module, monkeypatch):
    monkeypatch.delenv("DISCORD_TOKEN")
    with pytest.raises(ValueError, match="DISCORD_TOKEN"):
        importlib.reload(bot_module)


@pytest.mark.parametrize(("attempt", "delay"), [(1, 2), (3, 8), (6, 60), (50, 60)])
def test_retry_delay_is_capped(bot_module, attempt, delay):
    assert bot_module._retry_delay(attempt) == delay


async def test_every_cog_loads_and_registers_its_commands(bot_module, monkeypatch, tmp_path):
    """load_cogs() 會吞掉個別 cog 的例外，所以必須確認指令真的有註冊。"""
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "backups"))
    async with bot_module.create_bot() as bot:
        await bot_module.load_cogs(bot)
        assert {"MusicCog", "HistoryCog", "TTSCog", "MaintenanceCog"} <= set(bot.cogs)
        names = {c.name for c in bot.tree.get_commands()}
        assert {"play", "leave", "sites", "settings", "music_debug", "history", "tts"} <= names


def _scripted_bots(bot_module, monkeypatch, outcomes):
    created, sleeps = [], []

    class ScriptedBot:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def start(self, token, reconnect):
            assert reconnect is False
            outcome = outcomes.pop(0)
            if outcome is not None:
                raise outcome

    def create(offline_since=None):
        created.append(ScriptedBot())
        return created[-1]

    async def no_cogs(bot):
        pass

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(bot_module, "create_bot", create)
    monkeypatch.setattr(bot_module, "load_cogs", no_cogs)
    monkeypatch.setattr(bot_module, "asyncio", SimpleNamespace(sleep=fake_sleep, TimeoutError=asyncio.TimeoutError))
    return created, sleeps


async def test_network_failures_are_retried_with_a_new_bot(bot_module, monkeypatch):
    created, sleeps = _scripted_bots(
        bot_module,
        monkeypatch,
        [aiohttp.ClientError(), asyncio.TimeoutError(), RuntimeError("Session is closed"), None],
    )
    await bot_module.start_bot_with_retry()
    assert len(created) == 4
    assert sleeps == [2, 4, 8]


@pytest.mark.parametrize("error", [discord.LoginFailure("bad token"), RuntimeError("other")])
async def test_unrecoverable_errors_are_not_retried(bot_module, monkeypatch, error):
    created, _ = _scripted_bots(bot_module, monkeypatch, [error])
    with pytest.raises(type(error)):
        await bot_module.start_bot_with_retry()
    assert len(created) == 1


async def test_broken_cog_sends_alert_but_others_still_load(bot_module, monkeypatch):
    sent = []

    async def capture(message):
        sent.append(message)

    class PartlyBrokenBot:
        loaded = []  # noqa: RUF012

        async def load_extension(self, name):
            if name == "cogs.tts":
                raise RuntimeError("boom")
            self.loaded.append(name)

    monkeypatch.setattr(bot_module, "send_alert", capture)
    await bot_module.load_cogs(PartlyBrokenBot())
    assert "cogs.music" in PartlyBrokenBot.loaded
    assert len(sent) == 1
    assert "tts.py" in sent[0]


@pytest.mark.parametrize(("minutes", "alerts"), [(1, 0), (120, 1)])
async def test_long_outage_is_reported_once_after_recovery(bot_module, monkeypatch, minutes, alerts):
    sent = []

    async def capture(message):
        sent.append(message)

    async def no_sync(self, **kwargs):
        return []

    monkeypatch.setattr(bot_module, "send_alert", capture)
    monkeypatch.setattr(discord.app_commands.CommandTree, "sync", no_sync)
    bot = bot_module.create_bot(offline_since=bot_module.time.monotonic() - minutes * 60)
    monkeypatch.setattr(type(bot), "user", SimpleNamespace(name="Mujica", id=1))
    await bot.on_ready()
    await bot.on_ready()
    assert len(sent) == alerts
    assert bot_module._outage_start(bot, 0.0) > 0  # 連上過之後，下次斷線重新計時
    assert bot_module._outage_start(SimpleNamespace(), 5.0) == 5.0  # 還沒連上就沿用原本的時間
