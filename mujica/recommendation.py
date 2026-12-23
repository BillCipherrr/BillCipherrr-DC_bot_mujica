"""推薦歌曲的挑選規則（不依賴 discord）。

依序嘗試：個人常聽 → 伺服器熱門 → YouTube 搜尋，每一層都會排除佇列中、
正在播放與最近播過的歌。
"""
import asyncio
import logging
import os
import random
from collections.abc import Iterable
from typing import NamedTuple

from googleapiclient.discovery import build

import database
from mujica.song import Song
from mujica.urls import extract_video_id, normalize_title_for_dedup

logger = logging.getLogger(__name__)

RECENT_LIMIT = 20


def _build_youtube_client():
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        print("警告：未找到 YOUTUBE_API_KEY 環境變數，推薦只會使用播放紀錄。")
        return None
    try:
        return build('youtube', 'v3', developerKey=api_key)
    except Exception as e:
        logger.error("初始化 YouTube API 時發生錯誤", exc_info=e)
        return None


youtube = _build_youtube_client()


class RecommendationError(Exception):
    """找不到可推薦的歌曲。"""


class Recommendation(NamedTuple):
    url: str
    title: str
    source: str  # user_history / guild_top / youtube_api


async def recommend(song: Song, guild_id: int, user_id: int, active_urls: Iterable[str]) -> Recommendation:
    """以 `song` 為基準推薦下一首；`active_urls` 是佇列中與正在播放的歌曲網址。"""
    recent = database.get_recent_songs(guild_id, limit=RECENT_LIMIT)
    used_urls = set(active_urls) | {r['youtube_url'] for r in recent}
    used_ids = {extract_video_id(url or '') for url in used_urls} - {None}
    used_titles = {normalize_title_for_dedup(r['title']) for r in recent if r['title']}

    def is_duplicate(url: str, title: str) -> bool:
        return (
            url in used_urls  # 非 YouTube 來源沒有 video id，只能比對網址
            or extract_video_id(url) in used_ids
            or normalize_title_for_dedup(title) in used_titles
        )

    for source, rows in (
        ('user_history', database.get_user_top_songs(user_id, guild_id, limit=20)),
        ('guild_top', database.get_guild_top_songs(guild_id, limit=20)),
    ):
        candidates = [r for r in rows if not is_duplicate(r['youtube_url'], r['title'])]
        if candidates:
            chosen = random.choice(candidates[:5])
            return Recommendation(chosen['youtube_url'], chosen['title'], source)

    return await _search_youtube(song, used_ids, used_titles)


async def _search_youtube(song: Song, used_ids: set, used_titles: set) -> Recommendation:
    if not youtube:
        raise RecommendationError("歷史記錄不足且 YouTube API 未初始化，無法推薦歌曲。")
    if not extract_video_id(song.url or ''):
        raise RecommendationError("無法解析當前歌曲的 videoId。")

    # relatedToVideoId 自 2023/8 已廢棄，直接改用歌曲標題做關鍵字搜尋
    params = {
        'part': 'snippet',
        'type': 'video',
        'q': song.title or song.uploader or '',
        'maxResults': 10,
        'videoCategoryId': '10',
        'order': 'relevance',
        'safeSearch': 'none',
    }
    response = await asyncio.to_thread(lambda: youtube.search().list(**params).execute())

    unused = [item for item in response.get('items', []) if item['id']['videoId'] not in used_ids]
    # 優先挑標題也沒播過的，沒有的話放寬為只排除相同影片
    strict = [i for i in unused if normalize_title_for_dedup(i['snippet']['title']) not in used_titles]
    chosen = next(iter(strict or unused), None)
    if chosen is None:
        raise RecommendationError("找不到可推薦的歌曲。")
    return Recommendation(
        f"https://www.youtube.com/watch?v={chosen['id']['videoId']}", chosen['snippet']['title'], 'youtube_api'
    )
