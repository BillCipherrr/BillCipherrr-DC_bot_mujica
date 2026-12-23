"""離線測試共用的替身（Fake*）與 fixture。

原則：替身只能比真實 discord.py「更嚴格或一樣嚴格」，不能更寬鬆，否則測試會在
正式環境會壞掉的情況下照樣通過。FakeVoiceClient 的行為由
tests/test_fakes_contract.py 拿真實的 discord.VoiceClient 跑同一組情境比對；
修改替身時請一併更新那裡。
"""
import asyncio
import itertools
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import discord
import pytest
import yt_dlp

import database
from cogs.music import MusicCog
from mujica import recommendation

_id_counter = itertools.count(1)


def next_id():
    return next(_id_counter)


async def wait_until(predicate, timeout=2.0):
    """等到 predicate() 成立為止，逾時就讓測試失敗。

    用來取代固定秒數的 asyncio.sleep()：after 回呼來自另一條執行緒，機器忙碌時
    固定等待可能不夠久（偶發失敗），也可能因為根本沒等到而讓「沒發生」的斷言誤過。
    """
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            raise AssertionError("等待逾時：條件一直沒有成立")
        await asyncio.sleep(0.005)


async def settle(seconds=0.05):
    """給背景回呼一段時間跑完，只用在驗證「某件事不會發生」。"""
    await asyncio.sleep(seconds)


async def join_audio_threads():
    """等所有播放執行緒結束，並讓它們排進 event loop 的 coroutine 開始執行。"""
    for thread in threading.enumerate():
        if thread.name.startswith("audio-player"):
            await asyncio.to_thread(thread.join, 2)
    await asyncio.sleep(0.01)


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Message")


def check_message_limits(content=None, embed=None):
    """套用 Discord 的長度限制；真實 API 超過時會回 HTTP 400。"""
    problems = []
    if content is not None and len(content) > 2000:
        problems.append("content > 2000")
    if embed is not None:
        if len(embed.title or "") > 256:
            problems.append("embed.title > 256")
        if len(embed.description or "") > 4096:
            problems.append("embed.description > 4096")
        for field in embed.fields:
            if not field.value or len(field.value) > 1024:
                problems.append(f"embed field {field.name!r} 必須是 1-1024 字")
        if len(embed) > 6000:
            problems.append("embed 總長 > 6000")
    if problems:
        raise discord.HTTPException(SimpleNamespace(status=400, reason="Bad Request"), "; ".join(problems))


class FakeMessage:
    """discord.Message 的替身：只記錄 edit/delete，並和真實 API 一樣，
    對已刪除的訊息操作會丟出 NotFound。"""

    def __init__(self, content=None, embed=None, view=None):
        self.content = content
        self.embed = embed
        self.view = view
        self.deleted = False
        self.edits = []

    async def edit(self, **kwargs):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        if self.deleted:
            raise not_found()
        check_message_limits(kwargs.get("content"), kwargs.get("embed"))
        self.edits.append(kwargs)
        for k, v in kwargs.items():
            setattr(self, k, v)

    async def delete(self):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        if self.deleted:
            raise not_found()
        self.deleted = True


class FakeTextChannel:
    """discord.TextChannel 的替身：send() 只是把訊息記錄下來供測試斷言。"""

    def __init__(self, channel_id=None):
        self.id = channel_id or next_id()
        self.sent_messages = []
        self.past_messages = []  # history() 的內容，由舊到新

    async def history(self, *, limit=100, before=None):
        """和真實 API 一樣由新到舊、最多 limit 則。"""
        messages = [m for m in self.past_messages[::-1] if before is None or m.created_at < before]
        for message in messages[:limit]:
            await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
            yield message

    async def send(self, content=None, embed=None, view=None, allowed_mentions=None):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        check_message_limits(content, embed)
        msg = FakeMessage(content=content, embed=embed, view=view)
        self.sent_messages.append(msg)
        return msg

    @property
    def texts(self):
        return [m.content or "" for m in self.sent_messages]


class FakeUser:
    def __init__(self, user_id=None, name="TestUser"):
        self.id = user_id or next_id()
        self.name = name
        self.mention = f"<@{self.id}>"
        self.display_name = name
        self.display_avatar = SimpleNamespace(url="https://cdn.example/avatar.png")


class FakeVoiceState:
    def __init__(self, channel=None):
        self.channel = channel


class FakeMember(FakeUser):
    def __init__(self, user_id=None, name="TestMember", voice_channel=None, manage_guild=False):
        super().__init__(user_id, name)
        self.voice = FakeVoiceState(voice_channel) if voice_channel else None
        self.guild_permissions = discord.Permissions(manage_guild=manage_guild)


class FakeVoiceChannel:
    def __init__(self, channel_id=None, guild=None):
        self.id = channel_id or next_id()
        self.guild = guild
        # 測試用鉤子：依序設定 connect() 要丟出的例外（None 代表成功），
        # 讓 ensure_voice_connection 的重試迴圈可以被決定性地測試
        # （例如 [TimeoutError(), None] 代表第一次逾時、第二次成功）。
        self.connect_outcomes = None
        self.connect_calls = 0
        self.voice_states = {}  # user_id -> 狀態，同 discord.VoiceChannel.voice_states

    async def connect(self, timeout=30.0, reconnect=True):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self.connect_calls += 1
        if self.connect_outcomes:
            outcome = self.connect_outcomes.pop(0)
            if outcome is not None:
                raise outcome
        vc = FakeVoiceClient(channel=self)
        self.guild.voice_client = vc
        return vc


class FakeVoiceClient:
    """discord.VoiceClient 的替身。以下幾點刻意與真實行為一致（由
    test_fakes_contract.py 驗證），因為每一點都曾經可能讓測試誤過：

    - 只有「正在播放」時再次 play() 才會丟 ClientException；「暫停中」不會擋，
      而是直接把原本的歌換掉。
    - 未連線時 play() 會丟 ClientException。
    - disconnect() 會先 stop()，所以也會觸發 after 回呼，並從 guild 移除自己。
    - after 回呼在另一條執行緒執行，不在 event loop 上。
    """

    def __init__(self, channel=None):
        self.channel = channel
        self._connected = True
        self._playing = False
        self._paused = False
        self.play_calls = 0
        self.source = None
        self._after = None

    def is_connected(self):
        return self._connected

    def is_playing(self):
        return self._playing

    def is_paused(self):
        return self._paused

    def play(self, source, after=None):
        if not self._connected:
            raise discord.errors.ClientException("Not connected to voice.")
        if self._playing:
            raise discord.errors.ClientException("Already playing audio.")
        self._playing = True
        self._paused = False
        self.play_calls += 1
        self.source = source
        self._after = after

    def pause(self):
        if self._playing:
            self._playing = False
            self._paused = True

    def resume(self):
        if self._paused:
            self._playing = True
            self._paused = False

    def finish(self, error=None):
        """模擬音訊播完（或中途出錯）：真實情況由播放執行緒自己結束並呼叫 after。"""
        after, self._after = self._after, None
        self._playing = False
        self._paused = False
        self.source = None
        if after:
            threading.Thread(target=after, args=(error,), name="audio-player:fake", daemon=True).start()

    def stop(self):
        self.finish()

    async def move_to(self, channel):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self.channel = channel

    async def disconnect(self, force=False):
        self.stop()
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self._connected = False
        guild = getattr(self.channel, "guild", None)
        if guild is not None and guild.voice_client is self:
            guild.voice_client = None


class FakeGuild:
    def __init__(self, guild_id=None, voice_client=None):
        self.id = guild_id or next_id()
        self.name = "TestGuild"
        self.icon = None
        self.voice_client = voice_client
        self._members = {}
        self._channels = {}

    def add_member(self, member: FakeMember):
        self._members[member.id] = member

    def get_member(self, user_id):
        return self._members.get(user_id)

    async def query_members(self, *, user_ids, limit=5, cache=True):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        if not user_ids:
            raise ValueError("user_ids must contain at least 1 value")
        # 已離開的人不會出現在結果裡；Discord 一次最多回傳 100 人
        return [self._members[i] for i in user_ids if i in self._members][:min(100, limit)]

    def add_channel(self, channel):
        self._channels[channel.id] = channel

    def get_channel(self, channel_id):
        return self._channels.get(channel_id)

    get_channel_or_thread = get_channel


class FakeResponse:
    """discord.InteractionResponse 的替身：和真實物件一樣只能回應一次。"""

    def __init__(self, interaction):
        self._interaction = interaction
        self.deferred = False
        self.done = False
        self.sent = []
        self.edited = []

    def is_done(self):
        return self.done

    def _respond(self):
        if self.done:
            raise discord.InteractionResponded(self._interaction)
        self.done = True

    async def defer(self, *, ephemeral=False, thinking=False):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self._respond()
        self.deferred = True

    async def send_message(self, content=None, **kwargs):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self._respond()
        check_message_limits(content, kwargs.get("embed"))
        self.sent.append(((content,), kwargs))

    async def edit_message(self, **kwargs):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        self._respond()
        self.edited.append(kwargs)


class FakeFollowup:
    """interaction.followup 的替身：尚未回應前使用，真實 API 會回 404。"""

    def __init__(self, response):
        self._response = response
        self.sent = []

    async def send(self, content=None, **kwargs):
        await asyncio.sleep(0)  # 真實的網路呼叫一定會讓出控制權
        if not self._response.done:
            raise not_found()
        check_message_limits(content, kwargs.get("embed"))
        self.sent.append(((content,), kwargs))


class FakeInteraction:
    """一次使用者操作。每按一次按鈕、每下一次指令都是新的 interaction，
    同一個測試要操作第二次時請用 again()。"""

    def __init__(self, guild, channel, user):
        self.guild = guild
        self.channel = channel
        self.user = user
        self.app_permissions = discord.Permissions.all()
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self.response)

    def again(self, user=None):
        return FakeInteraction(self.guild, self.channel, user or self.user)

    @property
    def replies(self):
        return [args[0] or "" for args, _ in self.response.sent + self.followup.sent]


class FakeBot:
    def __init__(self, loop):
        self.user = FakeUser(user_id=999, name="MujicaBot")
        self.loop = loop  # after 回呼會從別的執行緒讀取，必須事先存好
        self._guilds = {}
        self.cogs = {}

    def register_guild(self, guild: FakeGuild):
        self._guilds[guild.id] = guild

    def get_guild(self, guild_id):
        return self._guilds.get(guild_id)

    def get_user(self, user_id):
        return None

    def get_cog(self, name):
        return self.cogs.get(name)


@pytest.fixture(autouse=True)
def isolate_environment(monkeypatch):
    """測試結果不能受開發者電腦影響：清掉會改變行為的環境變數，並擋下真實網路。"""
    for name in ("MUSIC_DEBUG", "MINIMAX_API_KEY", "GEMINI_API_KEY", "QUIZ_MODEL", "QUIZ_MONTHLY_BUDGET_USD", "ALERT_WEBHOOK_URL", "BACKUP_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(recommendation, "youtube", None)

    connect = socket.socket.connect

    def blocked(self, address):
        if self.family == getattr(socket, "AF_UNIX", None):  # 同一台電腦內的 socket 檔案，不算連網
            return connect(self, address)
        raise AssertionError(f"離線測試不可以連網：{address}")

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)


@pytest.fixture
async def fake_bot():
    return FakeBot(asyncio.get_running_loop())


@pytest.fixture
def music_cog(fake_bot, temp_db):
    cog = MusicCog(bot=fake_bot)
    fake_bot.cogs["MusicCog"] = cog
    return cog


@pytest.fixture
def make_interaction(fake_bot):
    """Factory：建立一個註冊在 fake_bot 裡的 FakeInteraction，預設會附帶一個
    已經「連線中」的 FakeVoiceClient；傳入 voice_client=None 可以拿到一個
    guild.voice_client 為 None 的情境（測試 ensure_voice_connection / 語音
    斷線重連邏輯時使用）。"""

    def _make(voice_client="default"):
        vc = FakeVoiceClient() if voice_client == "default" else voice_client
        guild = FakeGuild(voice_client=vc)
        if vc is not None:
            vc.channel = FakeVoiceChannel(guild=guild)
        fake_bot.register_guild(guild)
        channel = FakeTextChannel()
        guild.add_channel(channel)
        if vc is not None:
            guild.add_channel(vc.channel)
        user = FakeMember(voice_channel=guild.voice_client.channel if vc else None)
        user.guild = guild  # get_recommendation() 會讀取 requester.guild.id
        guild.add_member(user)
        return FakeInteraction(guild=guild, channel=channel, user=user)

    return _make


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    """把 database.DB_PATH 導向一個暫存檔並初始化資料表，讓測試可以真的
    呼叫 database.py 的 SQL，而不會動到專案根目錄的 dc_bot.db。每個測試都會
    自動套用，忘記宣告也不會寫進正式資料庫。"""
    db_path = tmp_path / "test.db"
    monkeypatch.setattr(database, "DB_PATH", str(db_path))
    database.setup_database()
    return db_path


class FakeYoutubeDL:
    """yt_dlp.YoutubeDL 的替身：完全不連網路，回傳/丟出目前測試透過
    patch_ytdlp fixture 設定好的結果。"""

    _next_result = None
    _next_exception = None
    calls = []  # noqa: RUF012  # (網址, 選項)，供測試確認解析的是哪一首

    def __init__(self, opts=None):
        self.opts = opts

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def extract_info(self, url, download=False):
        FakeYoutubeDL.calls.append((url, self.opts))
        if FakeYoutubeDL._next_exception is not None:
            raise FakeYoutubeDL._next_exception
        result = dict(FakeYoutubeDL._next_result or {})
        result.setdefault("url", "https://stream.example.com/audio.m4a")
        result.setdefault("title", "Fake Song")
        result.setdefault("duration", 120)
        result.setdefault("http_headers", {})
        return result


@pytest.fixture
def patch_ytdlp(monkeypatch):
    def _set(result=None, exception=None):
        FakeYoutubeDL._next_result = result
        FakeYoutubeDL._next_exception = exception

    FakeYoutubeDL.calls = []
    _set.calls = FakeYoutubeDL.calls
    monkeypatch.setattr(yt_dlp, "YoutubeDL", FakeYoutubeDL)
    yield _set
    FakeYoutubeDL._next_result = None
    FakeYoutubeDL._next_exception = None


class FakeAudioSource:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs

    def cleanup(self):
        pass


@pytest.fixture(autouse=True)
def patch_discord_audio(monkeypatch):
    """避免 play_next 真的產生 ffmpeg 子行程 / 建立真的音訊來源物件。"""
    monkeypatch.setattr(discord, "FFmpegPCMAudio", FakeAudioSource)
    monkeypatch.setattr(discord, "PCMVolumeTransformer", FakeAudioSource)


@pytest.fixture(autouse=True)
async def cleanup_pending_tasks(music_cog):
    """測試結束後收乾淨背景工作，避免漏到下一個測試、造成偶發失敗。"""
    yield
    await join_audio_threads()
    await music_cog.cog_unload()
