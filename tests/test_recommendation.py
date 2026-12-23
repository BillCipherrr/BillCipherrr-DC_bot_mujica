import pytest

import database
from mujica import recommendation
from mujica.song import Song


async def test_recommendation_prefers_user_history_over_guild_top(music_cog, make_interaction, temp_db):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    user_song_url = "https://www.youtube.com/watch?v=user_fav"
    guild_song_url = "https://www.youtube.com/watch?v=guild_fav"

    # 使用者自己聽過的歌（第一階段）
    database.log_song_play(guild_id, interaction.user.id, {"url": user_song_url, "title": "My Favorite", "duration": 90})
    # 別人聽過、更熱門的歌（第二階段）—— 因為第一階段已經有候選，應該被忽略
    database.log_song_play(guild_id, 555, {"url": guild_song_url, "title": "Guild Favorite", "duration": 90})
    database.log_song_play(guild_id, 555, {"url": guild_song_url, "title": "Guild Favorite", "duration": 90})
    conn = database.get_db_connection()
    conn.execute("UPDATE play_history SET played_at = 1 WHERE guild_id = ?", (guild_id,))
    conn.commit()
    conn.close()
    for i in range(20):
        database.log_song_play(guild_id, 555, {"url": f"https://www.youtube.com/watch?v=filler{i}", "title": f"Filler {i}", "duration": 60})

    rec = await music_cog.get_recommendation(Song(url="https://www.youtube.com/watch?v=current", title="Current Song", requester=interaction.user), guild_id, interaction.user.id)
    assert rec.rec_source == "user_history"
    assert rec.url == user_song_url


async def test_recommendation_falls_back_to_guild_top(music_cog, make_interaction, temp_db):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    popular_url = "https://www.youtube.com/watch?v=ccc"

    # 幫「另一個」使用者（555，不是 interaction.user）建立歷史，讓第一階段
    # （個人歷史）對 interaction.user 是空的，落到第二階段（伺服器熱門）。
    # 目標歌曲播兩次讓它在 play_count 上贏過下面 20 首填充歌，接著把它的
    # played_at 推到很久以前——否則它會是「剛剛播過」的歌，被最近 20 首的
    # 去重視窗排除掉（我們才剛把它記錄進歷史）。
    database.log_song_play(guild_id, 555, {"url": popular_url, "title": "Popular Song", "duration": 90})
    database.log_song_play(guild_id, 555, {"url": popular_url, "title": "Popular Song", "duration": 90})
    conn = database.get_db_connection()
    conn.execute("UPDATE play_history SET played_at = 1 WHERE guild_id = ?", (guild_id,))
    conn.commit()
    conn.close()
    for i in range(20):
        database.log_song_play(
            guild_id, 555, {"url": f"https://www.youtube.com/watch?v=filler{i}", "title": f"Filler {i}", "duration": 60}
        )

    rec = await music_cog.get_recommendation(
        Song(url="https://www.youtube.com/watch?v=aaa", title="Current Song", requester=interaction.user), guild_id, interaction.user.id
    )
    assert rec.rec_source == "guild_top"
    assert rec.url == popular_url


async def test_recommendation_excludes_song_already_in_queue(music_cog, make_interaction, temp_db):
    interaction = make_interaction()
    guild_id = interaction.guild.id
    only_candidate_url = "https://www.youtube.com/watch?v=only_candidate"

    # 播兩次讓它在 play_count 排序上贏過所有填充歌，確保它一定還留在「去重前」
    # 的候選池裡（原本只播一次時，跟 20 首填充歌的 play_count 打平，會被
    # get_user_top_songs 的 LIMIT 20 排序悄悄擠出候選池，導致這個測試其實
    # 跟佇列去重無關也會通過）；接著把 played_at 推到很久以前，避免被「最近
    # 20 首」去重視窗排除——這樣才能確保待會兒真正把它排除掉的，是佇列去重
    # 邏輯本身，而不是不小心又被最近播放去重或 LIMIT 排序擠掉。
    database.log_song_play(guild_id, interaction.user.id, {"url": only_candidate_url, "title": "Only Candidate", "duration": 90})
    database.log_song_play(guild_id, interaction.user.id, {"url": only_candidate_url, "title": "Only Candidate", "duration": 90})
    conn = database.get_db_connection()
    conn.execute("UPDATE play_history SET played_at = 1 WHERE guild_id = ?", (guild_id,))
    conn.commit()
    conn.close()
    for i in range(20):
        database.log_song_play(guild_id, interaction.user.id, {"url": f"https://www.youtube.com/watch?v=filler{i}", "title": f"Filler {i}", "duration": 60})

    # 已經在佇列裡了 -> 即使是使用者唯一的真實歷史候選，也不該被再推薦一次
    music_cog.get_queue(guild_id).append(Song(url=only_candidate_url, title="Only Candidate", requester=interaction.user))

    with pytest.raises(Exception, match="YouTube API 未初始化"):
        await music_cog.get_recommendation(Song(url="https://www.youtube.com/watch?v=current", title="Current Song", requester=interaction.user), guild_id, interaction.user.id)


async def test_recommendation_falls_back_to_youtube_api(music_cog, make_interaction, temp_db, monkeypatch):
    interaction = make_interaction()

    class FakeSearchRequest:
        def execute(self):
            return {
                "items": [
                    {"id": {"videoId": "yt_api_pick"}, "snippet": {"title": "From YouTube API"}},
                ]
            }

    class FakeSearch:
        def list(self, **params):
            return FakeSearchRequest()

    class FakeYoutubeClient:
        def search(self):
            return FakeSearch()

    monkeypatch.setattr(recommendation, "youtube", FakeYoutubeClient())

    rec = await music_cog.get_recommendation(
        Song(url="https://www.youtube.com/watch?v=current", title="Current Song", requester=interaction.user),
        interaction.guild.id,
        interaction.user.id,
    )
    assert rec.rec_source == "youtube_api"
    assert rec.url == "https://www.youtube.com/watch?v=yt_api_pick"
    assert rec.title == "From YouTube API"


async def test_recommendation_does_not_repeat_non_youtube_song(music_cog, make_interaction):
    """非 YouTube 網址沒有 video id，也必須能被排除。"""
    interaction = make_interaction()
    guild_id = interaction.guild.id
    url = "https://soundcloud.com/a/b"
    for _ in range(2):
        database.log_song_play(guild_id, interaction.user.id, {"url": url, "title": "Old Title", "duration": 1})
    for i in range(20):
        database.log_song_play(guild_id, 555, {"url": f"https://x/{i}", "title": f"Filler {i}", "duration": 1})
    current = Song(url=url, title="New Title", requester=interaction.user)
    music_cog.set_current_song(guild_id, current)
    with pytest.raises(recommendation.RecommendationError):
        await music_cog.get_recommendation(current, guild_id, interaction.user.id)
