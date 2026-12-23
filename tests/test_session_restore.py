import time

import pytest
from conftest import settle, wait_until

import database
from cogs.music import SESSION_MAX_AGE, MusicCog
from mujica.context import PlayContext
from mujica.song import Song
from mujica.state import LoopMode


def _songs(user, *names):
    return [Song(url=f"https://x/{n}", title=n, requester=user) for n in names]


@pytest.fixture
async def interrupted(music_cog, fake_bot, make_interaction, patch_ytdlp):
    """播放到一半被重啟：舊 cog 卸載、語音斷線，再建立新的 cog。"""
    interaction = make_interaction()
    guild = interaction.guild
    voice_channel = guild.voice_client.channel
    voice_channel.voice_states = {interaction.user.id: object(), fake_bot.user.id: object()}
    patch_ytdlp(result={})
    music_cog.get_queue(guild.id).extend(_songs(interaction.user, "A", "B", "C"))
    await music_cog.play_next(PlayContext.from_interaction(interaction))
    music_cog.toggle_loop_mode(guild.id, LoopMode.QUEUE)

    await music_cog.cog_unload()
    await guild.voice_client.disconnect(force=True)
    await settle()
    interaction.voice_channel = voice_channel
    interaction.new_cog = MusicCog(fake_bot)
    yield interaction
    await interaction.new_cog.cog_unload()


async def test_queue_resumes_after_restart(interrupted):
    guild, cog = interrupted.guild, interrupted.new_cog
    await cog.on_ready()
    assert guild.voice_client.is_playing()
    assert cog.get_current_song(guild.id).url == "https://x/A"  # 被中斷的那首重新播放
    assert [s.url for s in cog.get_queue(guild.id)] == ["https://x/B", "https://x/C"]
    assert cog.get_loop_mode(guild.id) == LoopMode.QUEUE
    assert cog.get_current_song(guild.id).requester is interrupted.user
    assert any("接續播放" in t for t in interrupted.channel.texts)


async def test_restores_only_once_per_startup(interrupted):
    cog = interrupted.new_cog
    await cog.on_ready()
    await cog.on_ready()
    assert interrupted.voice_channel.connect_calls == 1


async def test_requester_who_left_is_still_credited(interrupted):
    user_id = interrupted.user.id
    interrupted.guild._members.clear()
    await interrupted.new_cog.on_ready()
    assert interrupted.guild.voice_client.is_playing()
    assert interrupted.new_cog.get_current_song(interrupted.guild.id).requester.mention == f"<@{user_id}>"


@pytest.mark.parametrize("reason", ["nobody", "expired", "channel_deleted", "corrupt"])
async def test_does_not_resume_when_it_makes_no_sense(interrupted, reason):
    guild = interrupted.guild
    if reason == "nobody":
        interrupted.voice_channel.voice_states = {999: object()}  # 只剩機器人自己
    elif reason == "expired":
        database._execute("UPDATE playback_sessions SET saved_at = ?", (int(time.time()) - SESSION_MAX_AGE - 5,))
    elif reason == "channel_deleted":
        guild._channels.clear()
    else:
        database._execute("UPDATE playback_sessions SET data = '{'")
    await interrupted.new_cog.on_ready()
    assert guild.voice_client is None
    assert database.load_playback_sessions() == []


async def test_new_request_before_restore_wins(interrupted):
    cog, guild = interrupted.new_cog, interrupted.guild
    cog.get_queue(guild.id).extend(_songs(interrupted.user, "NEW"))
    await cog.on_ready()
    assert [s.title for s in cog.get_queue(guild.id)] == ["NEW"]


async def test_snapshot_is_removed_when_playback_ends(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    patch_ytdlp(result={})
    music_cog.get_queue(interaction.guild.id).extend(_songs(interaction.user, "A"))
    ctx = PlayContext.from_interaction(interaction)
    await music_cog.play_next(ctx)
    assert len(database.load_playback_sessions()) == 1
    interaction.guild.voice_client.finish()
    await wait_until(lambda: not database.load_playback_sessions())

    music_cog.get_queue(interaction.guild.id).extend(_songs(interaction.user, "A", "B"))
    await music_cog.play_next(ctx)
    await music_cog.stop_and_leave(ctx)
    assert database.load_playback_sessions() == []


async def test_songs_added_while_playing_are_saved(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    for n in "ab":
        patch_ytdlp(result={"webpage_url": f"https://x/{n}", "title": n})
        await MusicCog.play.callback(music_cog, interaction.again(), f"https://x/{n}")
    assert "https://x/b" in database.load_playback_sessions()[0]["data"]


def test_settings_survive_restart(music_cog, fake_bot):
    music_cog.set_playlist_enabled(1, False)
    music_cog.set_debug_mode(1, True)
    restarted = MusicCog(fake_bot)
    assert restarted.is_playlist_enabled(1) is False
    assert restarted.is_debug_enabled(1) is True
    assert restarted.is_playlist_enabled(2) is True
