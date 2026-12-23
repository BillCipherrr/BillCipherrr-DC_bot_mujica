import discord
import pytest
from conftest import FakeVoiceChannel

import services.voice as voice_module
from mujica.context import PlayContext
from mujica.song import Song
from mujica.state import LoopMode
from views.player_view import PlayerView


@pytest.fixture
def no_wait(monkeypatch):
    """跳過重試之間的等待，但仍然讓出控制權。"""
    real_sleep = voice_module.asyncio.sleep
    monkeypatch.setattr(voice_module.asyncio, "sleep", lambda seconds: real_sleep(0))


async def test_same_channel_reuses_connection(music_cog, make_interaction):
    vc = make_interaction().guild.voice_client
    assert await music_cog.ensure_voice_connection(vc.channel) is vc
    assert vc.channel.connect_calls == 0


async def test_moves_to_another_channel(music_cog, make_interaction):
    guild = make_interaction().guild
    vc = guild.voice_client
    other = FakeVoiceChannel(guild=guild)
    assert await music_cog.ensure_voice_connection(other) is vc
    assert vc.channel is other


async def test_failed_move_reconnects(music_cog, make_interaction, monkeypatch, no_wait):
    guild = make_interaction().guild
    old = guild.voice_client

    async def broken(channel):
        raise TimeoutError

    monkeypatch.setattr(old, "move_to", broken)
    other = FakeVoiceChannel(guild=guild)
    vc = await music_cog.ensure_voice_connection(other)
    assert vc is not old
    assert not old.is_connected()
    assert vc.channel is other


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (TimeoutError(), "逾時"),
        (discord.ClientException("busy"), "busy"),
        (discord.ConnectionClosed(None, shard_id=0, code=4006), "4006"),
        (OSError("down"), "down"),
    ],
)
async def test_gives_up_after_two_attempts_with_readable_reason(
    music_cog, make_interaction, no_wait, error, message
):
    guild = make_interaction(voice_client=None).guild
    channel = FakeVoiceChannel(guild=guild)
    channel.connect_outcomes = [error, error]
    with pytest.raises(RuntimeError, match=message):
        await music_cog.ensure_voice_connection(channel)
    assert channel.connect_calls == 2


@pytest.fixture
async def playing(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    patch_ytdlp(result={"duration": 100})
    music_cog.get_queue(interaction.guild.id).extend(
        Song(url=f"https://x/{i}", title=str(i), requester=interaction.user) for i in range(20)
    )
    await music_cog.play_next(PlayContext.from_interaction(interaction))
    return interaction


@pytest.mark.parametrize(
    ("button", "mode"),
    [("loop_one_button", LoopMode.SONG), ("loop_queue_button", LoopMode.QUEUE), ("shuffle_button", LoopMode.SHUFFLE)],
)
async def test_mode_buttons_toggle_and_highlight(music_cog, playing, button, mode):
    guild_id = playing.guild.id
    view = music_cog.get_player_view(guild_id)
    await getattr(view, button).callback(playing.again())
    assert music_cog.get_loop_mode(guild_id) == mode
    assert getattr(view, button).style == discord.ButtonStyle.primary
    await getattr(view, button).callback(playing.again())
    assert music_cog.get_loop_mode(guild_id) == LoopMode.NONE
    assert getattr(view, button).style == discord.ButtonStyle.secondary


async def test_shuffle_keeps_every_song(music_cog, playing, monkeypatch):
    queue = music_cog.get_queue(playing.guild.id)
    before = [s.url for s in queue]
    monkeypatch.setattr("random.shuffle", list.reverse)
    await music_cog.get_player_view(playing.guild.id).shuffle_button.callback(playing.again())
    assert [s.url for s in queue] == before[::-1]


async def test_recommend_button_highlight_is_cleared_when_turned_off(music_cog, playing):
    view = music_cog.get_player_view(playing.guild.id)
    await view.recommend_button.callback(playing.again())
    assert view.recommend_button.style == discord.ButtonStyle.primary
    await view.recommend_button.callback(playing.again())
    assert view.recommend_button.style == discord.ButtonStyle.secondary


def test_progress_bar_never_exceeds_its_width(music_cog):
    bar = PlayerView.create_progress_bar(None, 500, 100)[1]
    assert bar.count("─") == 20
