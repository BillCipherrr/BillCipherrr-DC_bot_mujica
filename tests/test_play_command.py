import pytest
from conftest import FakeMember

from cogs.music import MusicCog


async def _play(cog, interaction, url="https://www.youtube.com/watch?v=aaa"):
    await MusicCog.play.callback(cog, interaction, url)


async def test_requires_voice_channel(music_cog, make_interaction):
    interaction = make_interaction()
    interaction.user.voice = None
    await _play(music_cog, interaction)
    assert "語音頻道" in interaction.replies[0]
    assert not music_cog.get_queue(interaction.guild.id)


async def test_first_song_starts_and_second_is_queued(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    patch_ytdlp(result={"webpage_url": "https://www.youtube.com/watch?v=aaa", "title": "A"})
    await _play(music_cog, interaction)
    patch_ytdlp(result={"webpage_url": "https://www.youtube.com/watch?v=bbb", "title": "B"})
    await _play(music_cog, interaction.again())

    assert music_cog.get_current_song(guild_id).title == "A"
    assert [s.title for s in music_cog.get_queue(guild_id)] == ["B"]
    assert interaction.guild.voice_client.play_calls == 1


PLAYLIST = {
    "title": "List",
    "entries": [
        {"url": "https://www.youtube.com/watch?v=one", "title": "One"},
        None,
        {"url": "two", "title": "Two"},
    ],
}


async def test_playlist_entries_are_queued_in_order(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    patch_ytdlp(result=PLAYLIST)
    await _play(music_cog, interaction)
    assert music_cog.get_current_song(interaction.guild.id).url == "https://www.youtube.com/watch?v=one"
    assert [s.url for s in music_cog.get_queue(interaction.guild.id)] == ["https://www.youtube.com/watch?v=two"]


async def test_playlist_is_refused_when_disabled(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    music_cog.set_playlist_enabled(interaction.guild.id, False)
    patch_ytdlp(result=PLAYLIST)
    await _play(music_cog, interaction)
    assert "不允許播放列表" in interaction.replies[0]
    assert interaction.guild.voice_client.play_calls == 0


async def test_lookup_error_is_reported(music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    patch_ytdlp(exception=RuntimeError("Video unavailable"))
    await _play(music_cog, interaction)
    assert "Video unavailable" in interaction.replies[0]


@pytest.mark.parametrize("allowed", [True, False])
async def test_settings_toggle_requires_manage_guild(music_cog, make_interaction, allowed):
    from views.settings_view import SettingsView

    interaction = make_interaction()
    interaction.user = FakeMember(manage_guild=allowed)
    view = SettingsView(music_cog, interaction.guild.id)
    await view.toggle_playlist_button.callback(interaction)
    assert music_cog.is_playlist_enabled(interaction.guild.id) is not allowed
