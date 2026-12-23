import sqlite3

import aiohttp
import pytest

import cogs.maintenance as maintenance_module
import database
from cogs.maintenance import MaintenanceCog
from services import alerts


def test_backup_contains_the_data_and_keeps_only_newest(tmp_path):
    database.log_song_play(1, 7, {"url": "https://x/a", "title": "A", "duration": 1})
    folder = tmp_path / "backups"
    folder.mkdir()
    for day in range(1, 10):
        (folder / f"dc_bot-2020010{day}.db").touch()
    (folder / "keep-me.txt").touch()

    path = database.backup_database(str(folder), keep=3)

    conn = sqlite3.connect(path)
    assert conn.execute("SELECT title FROM songs").fetchall() == [("A",)]
    conn.close()
    names = sorted(p.name for p in folder.iterdir())
    assert names == ["dc_bot-20200108.db", "dc_bot-20200109.db", path.name, "keep-me.txt"]
    assert database.backup_database(str(folder), keep=3) == path  # 同一天可以重複執行


async def test_backup_failure_sends_alert(fake_bot, monkeypatch, tmp_path):
    sent = []

    async def capture(message):
        sent.append(message)

    monkeypatch.setattr(maintenance_module, "send_alert", capture)
    blocker = tmp_path / "file"
    blocker.touch()
    monkeypatch.setenv("BACKUP_DIR", str(blocker / "sub"))
    await MaintenanceCog(fake_bot).daily_backup.coro(MaintenanceCog(fake_bot))
    assert "備份失敗" in sent[0]


class FakeWebhook:
    def __init__(self, status=204, error=None):
        self.status, self.error, self.posts = status, error, []

    def __call__(self, *args, **kwargs):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, json):
        if self.error:
            raise self.error
        self.posts.append((url, json))
        return self


async def test_alert_without_webhook_is_only_logged():
    assert await alerts.send_alert("x") is False  # 有連網的話會被離線防護擋下並失敗


async def test_alert_is_posted_without_pinging_anyone(monkeypatch):
    hook = FakeWebhook()
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hook/secret")
    monkeypatch.setattr(aiohttp, "ClientSession", hook)
    assert await alerts.send_alert("@everyone " + "長" * 3000) is True
    url, payload = hook.posts[0]
    assert url == "https://hook/secret"
    assert len(payload["content"]) <= 2000
    assert payload["allowed_mentions"] == {"parse": []}


@pytest.mark.parametrize("hook", [FakeWebhook(status=500), FakeWebhook(error=OSError("https://hook/secret"))])
async def test_alert_failure_never_raises_or_leaks_url(monkeypatch, caplog, hook):
    monkeypatch.setenv("ALERT_WEBHOOK_URL", "https://hook/secret")
    monkeypatch.setattr(aiohttp, "ClientSession", hook)
    assert await alerts.send_alert("x") is False
    assert "secret" not in caplog.text
