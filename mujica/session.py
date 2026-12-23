"""播放佇列快照的序列化（不依賴 discord），用來在重啟後接續播放。"""
import json
from dataclasses import asdict, dataclass

from mujica.song import Song
from mujica.state import LoopMode


@dataclass(frozen=True)
class SavedUser:
    """重啟後找不到原本的 Member 物件時的替代，只提供播放流程會用到的欄位。"""

    id: int

    @property
    def mention(self) -> str:
        return f"<@{self.id}>"


@dataclass
class PlaybackSession:
    voice_channel_id: int
    text_channel_id: int
    user_id: int
    loop_mode: str
    songs: list[dict]  # 第一首是中斷時正在播放的歌

    @classmethod
    def capture(cls, *, voice_channel_id, text_channel_id, user_id, loop_mode: LoopMode, songs) -> "PlaybackSession":
        return cls(
            voice_channel_id, text_channel_id, user_id, loop_mode.name,
            [
                {"url": s.url, "title": s.title, "requester_id": s.requester.id, "rec_source": s.rec_source}
                for s in songs
            ],
        )

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_json(cls, data: str) -> "PlaybackSession":
        return cls(**json.loads(data))

    def restore_songs(self, find_user) -> list[Song]:
        """`find_user(id)` 找不到人時回傳 None。"""
        return [
            Song(
                url=s["url"],
                title=s["title"],
                requester=find_user(s["requester_id"]) or SavedUser(s["requester_id"]),
                rec_source=s["rec_source"],
            )
            for s in self.songs
        ]
