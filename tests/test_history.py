import pytest

import database
from cogs.history import HistoryCog


@pytest.fixture
def history_cog(fake_bot):
    return HistoryCog(fake_bot)


def _log(guild_id, user_id, title, url="https://x/a"):
    database.log_song_play(guild_id, user_id, {"url": url, "title": title, "duration": 1})


async def test_empty_history_is_reported(history_cog, make_interaction):
    interaction = make_interaction()
    await HistoryCog.user_history.callback(history_cog, interaction, None)
    assert "沒有任何播放紀錄" in interaction.replies[0]


async def test_server_history_lists_song_and_requester(history_cog, make_interaction):
    interaction = make_interaction()
    _log(interaction.guild.id, interaction.user.id, "My Song")
    await HistoryCog.server_history.callback(history_cog, interaction)
    description = interaction.response.sent[0][1]["embed"].description
    assert "My Song" in description
    assert interaction.user.mention in description
