import importlib.util
import re
from pathlib import Path

import mujica.ytdlp as ytdlp_module
from mujica import urls


def test_resolve_node_path_prefers_newest_nvm_version(monkeypatch):
    monkeypatch.setattr(
        ytdlp_module.glob,
        "glob",
        lambda pattern: [
            "/home/user/.nvm/versions/node/v18.20.0/bin/node",
            "/home/user/.nvm/versions/node/v20.11.0/bin/node",
        ],
    )
    monkeypatch.setattr(ytdlp_module.shutil, "which", lambda name: "/usr/bin/node")

    assert ytdlp_module._resolve_node_path() == "/home/user/.nvm/versions/node/v20.11.0/bin/node"


def test_resolve_node_path_falls_back_to_path_when_no_nvm(monkeypatch):
    monkeypatch.setattr(ytdlp_module.glob, "glob", lambda pattern: [])
    monkeypatch.setattr(ytdlp_module.shutil, "which", lambda name: "/usr/bin/node")

    assert ytdlp_module._resolve_node_path() == "/usr/bin/node"


def test_resolve_node_path_none_when_nothing_found(monkeypatch):
    monkeypatch.setattr(ytdlp_module.glob, "glob", lambda pattern: [])
    monkeypatch.setattr(ytdlp_module.shutil, "which", lambda name: None)

    assert ytdlp_module._resolve_node_path() is None


def test_build_ffmpeg_options_injects_user_agent_and_headers():
    headers = {
        "User-Agent": "Mozilla/5.0 Test",
        "Referer": "https://example.com",
        "Accept-Encoding": "gzip",  # 必須被排除在 -headers 區塊之外
    }
    opts = ytdlp_module.build_ffmpeg_options(headers)
    assert "-user_agent" in opts["before_options"]
    assert "Mozilla/5.0 Test" in opts["before_options"]
    assert "Referer: https://example.com" in opts["before_options"]
    assert "Accept-Encoding" not in opts["before_options"].split("-headers")[-1]
    assert "-reconnect_on_http_error 4xx,5xx" in opts["before_options"]


def test_build_ffmpeg_options_no_headers_leaves_base_options_intact():
    opts = ytdlp_module.build_ffmpeg_options(None)
    assert "-user_agent" not in opts["before_options"]
    assert opts["before_options"].startswith("-reconnect 1 -reconnect_streamed 1")


def test_normalize_youtube_url_expands_short_link():
    assert (
        urls.normalize_youtube_url("https://youtu.be/abc123?t=5")
        == "https://www.youtube.com/watch?v=abc123?t=5"
    )


def test_extract_video_id_from_standard_url():
    assert urls.extract_video_id("https://www.youtube.com/watch?v=abc123&list=xyz") == "abc123"


def test_extract_video_id_from_short_url():
    assert urls.extract_video_id("https://youtu.be/abc123") == "abc123"


def test_normalize_title_for_dedup_strips_punctuation_and_case():
    assert urls.normalize_title_for_dedup(
        "  Song Title!! (Official MV) "
    ) == urls.normalize_title_for_dedup("song title official mv")


def test_cookiefile_applies_to_both_info_extract_and_stream(monkeypatch):
    """/play 的資訊提取階段同樣會被 YouTube 要求登入，必須也帶 cookies。

    載入一份獨立的模組副本，不 reload 原本的模組，避免其他模組手上的設定變成舊物件。
    """
    monkeypatch.setenv("YTDLP_COOKIEFILE", "/tmp/cookies.txt")
    spec = importlib.util.spec_from_file_location("ytdlp_copy", ytdlp_module.__file__)
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    assert copy.YDL_OPTS_INFO_EXTRACT["cookiefile"] == "/tmp/cookies.txt"
    assert copy.YDL_OPTS_STREAM["cookiefile"] == "/tmp/cookies.txt"


def test_playback_dependencies_are_pinned():
    """沒寫版本時 Dependabot 不會開 PR，部署的 pip install 也不會升級已安裝的套件。"""
    requirements = (Path(__file__).parent.parent / "requirements.txt").read_text()
    for package in (r"yt-dlp\[default\]", r"discord\.py\[voice\]"):
        assert re.search(rf"^{package}==\S+$", requirements, re.MULTILINE), package
