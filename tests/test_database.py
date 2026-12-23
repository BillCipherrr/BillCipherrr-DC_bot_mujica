import sqlite3

import pytest

import database


def _log(guild, user, n, title=None):
    database.log_song_play(guild, user, {"url": f"https://x/{n}", "title": title or f"Song {n}", "duration": 1})


def test_song_is_stored_once_but_every_play_is_counted():
    _log(1, 7, "a")
    _log(1, 7, "a")
    conn = sqlite3.connect(database.DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM songs").fetchone()[0] == 1
    conn.close()
    assert database.get_server_history(1)[0]["play_count"] == 2


def test_server_queries_never_return_other_guilds():
    _log(1, 7, "here")
    _log(2, 7, "elsewhere")
    for rows in (
        database.get_server_history(1),
        database.get_guild_top_songs(1),
        database.get_recent_songs(1),
        database.get_user_top_songs(7, 1),
    ):
        assert [r["youtube_url"] for r in rows] == ["https://x/here"]


def test_top_songs_are_ordered_by_play_count_and_limited():
    for n, plays in (("few", 1), ("most", 3), ("some", 2)):
        for _ in range(plays):
            _log(1, 7, n)
    assert [r["youtube_url"] for r in database.get_guild_top_songs(1, limit=2)] == ["https://x/most", "https://x/some"]


def test_setup_database_can_run_again_without_losing_data():
    _log(1, 7, "a")
    database.setup_database()
    assert len(database.get_recent_songs(1)) == 1


def test_missing_required_song_fields_are_rejected():
    with pytest.raises(sqlite3.IntegrityError):
        database.log_song_play(1, 7, {"url": "https://x/a", "title": None, "duration": 1})
