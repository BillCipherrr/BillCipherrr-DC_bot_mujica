"""契約測試：同一組情境分別跑「真實的 discord.VoiceClient」與 FakeVoiceClient。

其他測試都建立在 FakeVoiceClient 上，如果它的行為跟 discord.py 不同，測試通過也
不代表正式環境會動。升級 discord.py 後若這裡失敗，代表替身需要跟著更新。
真實的 VoiceClient 只替換掉網路連線，AudioPlayer 執行緒與狀態機都是原版。
"""
import asyncio
import inspect
import threading
from types import SimpleNamespace

import discord
import pytest
from conftest import (
    FakeInteraction,
    FakeResponse,
    FakeVoiceChannel,
    FakeVoiceClient,
    join_audio_threads,
    wait_until,
)


class SilentSource(discord.AudioSource):
    def read(self):
        return b"\x00" * 10

    def is_opus(self):
        return True


class OfflineVoiceClient(discord.VoiceClient):
    def __init__(self, guild, loop):
        self.guild_ref = guild

        async def nothing(*args, **kwargs):
            self.connected = False

        async def speak(state):
            pass

        self.connected = True
        self._player = None
        self.channel = SimpleNamespace(guild=guild, _get_voice_client_key=lambda: (guild.id, "guild_id"))
        self._connection = SimpleNamespace(
            is_connected=lambda: self.connected, disconnect=nothing, ws=SimpleNamespace(speak=speak)
        )

        def remove(key):
            guild.voice_client = None

        self.client = SimpleNamespace(loop=loop, _connection=SimpleNamespace(_remove_voice_client=remove))

    def send_audio_packet(self, data, *, encode=True):
        pass


@pytest.fixture(params=["real", "fake"])
async def vc(request):
    guild = SimpleNamespace(id=1, voice_client=None)
    if request.param == "real":
        client = OfflineVoiceClient(guild, asyncio.get_running_loop())
    else:
        client = FakeVoiceClient(channel=FakeVoiceChannel(guild=guild))
    guild.voice_client = client
    client.test_guild = guild
    yield client
    client.stop()
    await join_audio_threads()


async def test_play_while_playing_is_rejected(vc):
    vc.play(SilentSource())
    with pytest.raises(discord.ClientException):
        vc.play(SilentSource())


async def test_play_while_paused_silently_replaces_the_song(vc):
    vc.play(SilentSource())
    old_player = getattr(vc, "_player", None)
    vc.pause()
    vc.play(SilentSource())
    assert vc.is_playing() and not vc.is_paused()
    if old_player:
        old_player.stop()


async def test_play_when_disconnected_is_rejected(vc):
    await vc.disconnect(force=True)
    with pytest.raises(discord.ClientException):
        vc.play(SilentSource())


async def test_pause_and_resume_states(vc):
    vc.pause()
    assert not vc.is_paused()  # 沒有東西在播時 pause 不會變成「暫停中」
    vc.play(SilentSource())
    vc.pause()
    assert vc.is_paused() and not vc.is_playing()
    vc.resume()
    assert vc.is_playing() and not vc.is_paused()


@pytest.mark.parametrize("paused", [False, True])
async def test_stop_calls_after_once_from_another_thread(vc, paused):
    calls = []
    vc.play(SilentSource(), after=lambda error: calls.append((error, threading.current_thread())))
    if paused:
        vc.pause()
    vc.stop()
    assert not vc.is_playing() and not vc.is_paused()
    await wait_until(lambda: calls)
    vc.stop()
    assert len(calls) == 1
    error, thread = calls[0]
    assert error is None
    assert thread is not threading.main_thread()


async def test_disconnect_triggers_after_and_leaves_guild(vc):
    calls = []
    vc.play(SilentSource(), after=calls.append)
    await vc.disconnect(force=True)
    await wait_until(lambda: calls)
    assert not vc.is_connected()
    assert vc.test_guild.voice_client is None


@pytest.mark.parametrize("name", ["play", "pause", "resume", "stop", "disconnect", "move_to", "is_playing"])
def test_fake_methods_exist_on_real_client(name):
    real = inspect.signature(getattr(discord.VoiceClient, name)).parameters
    fake = inspect.signature(getattr(FakeVoiceClient, name)).parameters
    assert set(fake) <= set(real)


async def test_interaction_can_only_be_answered_once():
    interaction = FakeInteraction(guild=None, channel=None, user=None)
    with pytest.raises(discord.NotFound):
        await interaction.followup.send("還沒回應就 followup")
    await interaction.response.defer()
    with pytest.raises(discord.InteractionResponded):
        await interaction.response.send_message("第二次回應")
    for name in ("defer", "send_message", "edit_message", "is_done"):
        assert hasattr(discord.InteractionResponse, name) and hasattr(FakeResponse, name)
