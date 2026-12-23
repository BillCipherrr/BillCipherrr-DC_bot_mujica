"""曾經在正式環境發生、或已重現過的問題；每個測試對應一個使用者看得到的症狀。"""
import asyncio

import pytest
from conftest import FakeMember, settle, wait_until

import cogs.music as music_module
import database
from cogs.history import HistoryCog
from cogs.music import MusicCog
from mujica.context import PlayContext
from mujica.song import Song
from mujica.state import LoopMode
from views.player_view import PlayerView

A = "https://www.youtube.com/watch?v=aaa"
B = "https://www.youtube.com/watch?v=bbb"


async def _start(cog, interaction, *urls):
    cog.get_queue(interaction.guild.id).extend(Song(url=u, title=u[-3:], requester=interaction.user) for u in urls)
    await cog.play_next(PlayContext.from_interaction(interaction))
    return cog.get_player_view(interaction.guild.id)


async def test_skip_in_song_loop_moves_to_next_song(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    patch_ytdlp(result={})
    view = await _start(music_cog, interaction, A, B)
    music_cog.set_loop_mode(guild_id, LoopMode.SONG)

    await view.skip_button.callback(interaction)
    await wait_until(lambda: interaction.guild.voice_client.play_calls == 2)
    assert music_cog.get_current_song(guild_id).url == B

    # 跳過只影響那一次；B 自然播完後仍然要單曲循環
    interaction.guild.voice_client.finish()
    await wait_until(lambda: interaction.guild.voice_client.play_calls == 3)
    assert music_cog.get_current_song(guild_id).url == B


async def test_skip_in_queue_loop_keeps_song_for_next_round(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    patch_ytdlp(result={})
    view = await _start(music_cog, interaction, A, B)
    music_cog.set_loop_mode(guild_id, LoopMode.QUEUE)
    await view.skip_button.callback(interaction)
    await wait_until(lambda: interaction.guild.voice_client.play_calls == 2)
    assert [s.url for s in music_cog.get_queue(guild_id)] == [A]


async def test_stop_does_not_rejoin_the_voice_channel(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    channel = interaction.guild.voice_client.channel
    patch_ytdlp(result={})
    view = await _start(music_cog, interaction, A, B)

    await view.stop_button.callback(interaction)
    await settle()
    assert interaction.guild.voice_client is None
    assert channel.connect_calls == 0
    summaries = [m for m in interaction.channel.sent_messages if m.embed and "播放摘要" in m.embed.title]
    assert len(summaries) == 1


async def test_stop_during_retry_delay_cancels_the_retry(music_cog, make_interaction, monkeypatch, patch_ytdlp):
    monkeypatch.setattr(music_module, "PLAY_FAILURE_RETRY_DELAY", 0.02)
    interaction = make_interaction()
    channel = interaction.guild.voice_client.channel
    ctx = PlayContext.from_interaction(interaction)
    retry = asyncio.create_task(music_cog._retry_after_failure(ctx))
    await asyncio.sleep(0)
    await music_cog.stop_and_leave(ctx)
    await retry
    await settle()
    assert channel.connect_calls == 0


async def test_song_without_metadata_still_plays(music_cog, make_interaction, patch_ytdlp):
    """非 YouTube 來源常常把 view_count、duration 等欄位回傳為 None。"""
    interaction = make_interaction()
    patch_ytdlp(result={
        "title": "S", "view_count": None, "duration": None, "uploader": None, "http_headers": None, "thumbnail": None,
    })
    await _start(music_cog, interaction, A)
    assert interaction.guild.voice_client.is_playing()
    assert not any("發生錯誤" in t for t in interaction.channel.texts)
    assert len(database.get_recent_songs(interaction.guild.id)) == 1


async def test_very_long_titles_fit_discord_limits(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    patch_ytdlp(result={"title": "長" * 500, "uploader": "名" * 500})
    music_cog.get_queue(guild_id).extend(
        Song(url=f"https://x/{i}", title="長" * 500, requester=interaction.user) for i in range(8)
    )
    await music_cog.play_next(PlayContext.from_interaction(interaction))
    assert music_cog.get_player_message(guild_id) is not None
    music_cog.get_state(guild_id).session_songs *= 25
    await music_cog._send_session_summary(interaction.channel, guild_id)


async def test_playlist_skips_entries_without_url_or_title(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    patch_ytdlp(result={"title": None, "entries": [{"title": "沒有網址"}, {"url": A, "title": None}]})
    await MusicCog.play.callback(music_cog, interaction, "https://list")
    assert music_cog.get_current_song(interaction.guild.id).url == A
    assert not music_cog.get_queue(interaction.guild.id)


async def test_user_history_hides_songs_from_other_servers(fake_bot, make_interaction):
    interaction = make_interaction()
    user = interaction.user
    database.log_song_play(interaction.guild.id, user.id, {"url": A, "title": "這裡的歌", "duration": 1})
    database.log_song_play(interaction.guild.id + 1000, user.id, {"url": B, "title": "別處的歌", "duration": 1})
    await HistoryCog.user_history.callback(HistoryCog(fake_bot), interaction, None)
    description = interaction.response.sent[0][1]["embed"].description
    assert "這裡的歌" in description
    assert "別處的歌" not in description


@pytest.mark.parametrize(
    ("where", "manager", "allowed"),
    [("same", False, True), ("none", False, False), ("other", False, False), ("none", True, True)],
)
async def test_only_listeners_or_managers_control_playback(music_cog, make_interaction, where, manager, allowed):
    from conftest import FakeVoiceChannel

    interaction = make_interaction()
    channels = {"same": interaction.guild.voice_client.channel, "other": FakeVoiceChannel(), "none": None}
    clicker = FakeMember(voice_channel=channels[where], manage_guild=manager)
    view = PlayerView(music_cog, PlayContext.from_interaction(interaction))

    click = interaction.again(user=clicker)
    assert await view.interaction_check(click) is allowed
    assert bool(click.replies) is not allowed

    leave = interaction.again(user=clicker)
    await MusicCog.leave.callback(music_cog, leave)
    assert (interaction.guild.voice_client is None) is allowed


async def test_idle_timer_actually_leaves_the_channel(music_cog, make_interaction, monkeypatch):
    monkeypatch.setattr(music_module, "IDLE_DISCONNECT_DELAY", 0)
    interaction = make_interaction()
    await music_cog.start_disconnect_timer(PlayContext.from_interaction(interaction))
    await wait_until(lambda: interaction.guild.voice_client is None)
    assert any("自動離開" in t for t in interaction.channel.texts)
