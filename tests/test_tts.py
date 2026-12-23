import os
import tempfile

import aiohttp
import pytest
from conftest import settle, wait_until

import cogs.tts as tts_module
from cogs.music import MusicCog
from cogs.tts import TTSCog
from mujica.context import PlayContext
from mujica.song import Song

# https://platform.minimax.io/docs/api-reference/speech-t2a-http（2026-12-23 查閱）
SUPPORTED_MODELS = {
    "speech-2.8-hd", "speech-2.8-turbo", "speech-2.6-hd", "speech-2.6-turbo",
    "speech-02-hd", "speech-02-turbo", "speech-01-hd", "speech-01-turbo",
}
OK_BODY = {"base_resp": {"status_code": 0}, "data": {"audio": b"mp3".hex()}}


class FakeApi:
    def __init__(self):
        self.status = 200
        self.body = OK_BODY
        self.requests = []
        self.on_request = None

    def session(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, headers, json):
        self.requests.append(json)
        if self.on_request:
            self.on_request()
        return self

    async def json(self):
        return self.body

    async def text(self):
        return str(self.body)


@pytest.fixture
def api(monkeypatch, tmp_path):
    fake = FakeApi()
    monkeypatch.setattr(aiohttp, "ClientSession", fake.session)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "tts"))
    os.mkdir(tmp_path / "tts")
    fake.tempdir = tmp_path / "tts"
    return fake


@pytest.fixture
def tts(fake_bot, music_cog, monkeypatch):
    monkeypatch.setenv("MINIMAX_API_KEY", "key")
    return TTSCog(fake_bot)


async def _say(tts, interaction, text="你好"):
    await TTSCog.tts.callback(tts, interaction, text)


async def test_uses_a_supported_model_and_plays(tts, api, make_interaction):
    interaction = make_interaction()
    await _say(tts, interaction)
    assert api.requests[0]["model"] in SUPPORTED_MODELS
    assert api.requests[0]["text"] == "你好"
    assert interaction.guild.voice_client.is_playing()
    interaction.guild.voice_client.finish()
    await wait_until(lambda: not os.listdir(api.tempdir))  # 暫存檔播完要刪除


async def test_song_requested_during_tts_plays_afterwards(tts, api, music_cog, make_interaction, patch_ytdlp):
    interaction = make_interaction()
    vc = interaction.guild.voice_client
    await _say(tts, interaction)
    patch_ytdlp(result={"webpage_url": "https://x/a", "title": "A"})
    await MusicCog.play.callback(music_cog, interaction.again(), "https://x/a")
    assert vc.play_calls == 1  # 只有 TTS

    vc.finish()
    await wait_until(lambda: vc.play_calls == 2)
    assert music_cog.get_current_song(interaction.guild.id).title == "A"


async def test_idle_timer_starts_after_tts(tts, api, music_cog, make_interaction):
    interaction = make_interaction()
    await _say(tts, interaction)
    interaction.guild.voice_client.finish()
    await wait_until(lambda: music_cog.get_state(interaction.guild.id).disconnect_timer is not None)


@pytest.mark.parametrize("paused", [False, True])
async def test_never_interrupts_music(tts, api, music_cog, make_interaction, patch_ytdlp, paused):
    interaction = make_interaction()
    vc = interaction.guild.voice_client
    channel = vc.channel
    patch_ytdlp(result={})
    music_cog.get_queue(interaction.guild.id).append(Song(url="https://x/a", title="A", requester=interaction.user))
    await music_cog.play_next(PlayContext.from_interaction(interaction))
    if paused:
        vc.pause()
    from conftest import FakeVoiceChannel

    interaction.user.voice.channel = FakeVoiceChannel(guild=interaction.guild)  # 從別的頻道使用也不能把機器人拉走
    await _say(tts, interaction)
    assert "正在播放" in interaction.replies[0]
    assert vc.play_calls == 1
    assert vc.channel is channel
    assert api.requests == []


async def test_music_started_while_waiting_for_api_wins(tts, api, make_interaction):
    interaction = make_interaction()
    vc = interaction.guild.voice_client
    api.on_request = lambda: vc.play(object())
    await _say(tts, interaction)
    assert "正在播放" in interaction.replies[-1]
    assert vc.play_calls == 1
    assert not os.listdir(api.tempdir)


@pytest.mark.parametrize(
    ("status", "body", "message"),
    [
        (500, "x" * 5000, "HTTP 500"),
        (200, {"base_resp": {"status_code": 2013, "status_msg": "invalid model"}}, "invalid model"),
        (200, {"base_resp": {"status_code": 0}, "data": None}, "格式不符"),
        (200, {"base_resp": {"status_code": 0}, "data": {"audio": ""}}, "為空"),
    ],
)
async def test_api_errors_are_reported(tts, api, make_interaction, status, body, message):
    interaction = make_interaction()
    api.status, api.body = status, body
    await _say(tts, interaction)
    await settle(0)
    assert message in interaction.replies[-1]
    assert not interaction.guild.voice_client.is_playing()


async def test_input_checks(tts, api, fake_bot, make_interaction, monkeypatch):
    interaction = make_interaction()
    await _say(tts, interaction, "字" * 301)
    assert "300" in interaction.replies[0]

    interaction = make_interaction()
    interaction.user.voice = None
    await _say(tts, interaction)
    assert "語音頻道" in interaction.replies[0]

    tts.minimax_api_key = None
    interaction = make_interaction()
    await _say(tts, interaction)
    assert "MINIMAX_API_KEY" in interaction.replies[0]
    assert tts_module and api.requests == []
