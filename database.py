import sqlite3
import time
from contextlib import closing
from pathlib import Path

DB_PATH = './dc_bot.db'

def get_db_connection():
    """建立並返回資料庫連線。"""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def setup_database():
    """初始化資料庫，建立所需的資料表。"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # 建立 songs 資料表
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS songs (
            song_id INTEGER PRIMARY KEY AUTOINCREMENT,
            youtube_url TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            duration INTEGER NOT NULL
        )
    ''')

    # 建立 play_history 資料表
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS play_history (
            history_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            song_id INTEGER NOT NULL,
            played_at TIMESTAMP NOT NULL,
            FOREIGN KEY (song_id) REFERENCES songs (song_id)
        )
    ''')

    # 每個伺服器的設定
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS guild_settings (
            guild_id INTEGER PRIMARY KEY,
            playlist_enabled INTEGER NOT NULL DEFAULT 1,
            debug_mode INTEGER
        )
    ''')

    # 播放中的佇列快照，重啟後用來接續播放；停止播放就刪除
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS playback_sessions (
            guild_id INTEGER PRIMARY KEY,
            data TEXT NOT NULL,
            saved_at INTEGER NOT NULL
        )
    ''')

    # 問答遊戲：管理員開放出題的頻道，以及不想被出題的使用者（不分伺服器）。
    # 舊的 quiz_channels 是在「不會傳給第三方」的說明下開放的，不能沿用到會傳給 Google 的版本
    cursor.execute('DROP TABLE IF EXISTS quiz_channels')
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS quiz_ai_channels (
            guild_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            PRIMARY KEY (guild_id, channel_id)
        )
    ''')
    cursor.execute('CREATE TABLE IF NOT EXISTS quiz_optouts (user_id INTEGER PRIMARY KEY)')
    # 每次呼叫 AI 出題的估計花費，用來限制每日場次與每月花費
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS quiz_usage (
            usage_id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            created_at INTEGER NOT NULL,
            cost_usd REAL NOT NULL
        )
    ''')

    conn.commit()
    conn.close()
    print("資料庫已成功設定。")

def log_song_play(guild_id: int, user_id: int, song_info: dict):
    """記錄一首歌的播放歷史。"""
    conn = get_db_connection()
    cursor = conn.cursor()

    # 1. 查找或插入歌曲
    cursor.execute("SELECT song_id FROM songs WHERE youtube_url = ?", (song_info['url'],))
    result = cursor.fetchone()
    
    if result:
        song_id = result['song_id']
    else:
        cursor.execute(
            "INSERT INTO songs (youtube_url, title, duration) VALUES (?, ?, ?)",
            (song_info['url'], song_info['title'], song_info['duration'])
        )
        song_id = cursor.lastrowid

    # 2. 插入播放紀錄
    cursor.execute(
        "INSERT INTO play_history (guild_id, user_id, song_id, played_at) VALUES (?, ?, ?, ?)",
        (guild_id, user_id, song_id, int(time.time()))
    )

    conn.commit()
    conn.close()

def get_user_history(user_id: int, guild_id: int, limit: int = 10) -> list:
    """獲取指定使用者在此伺服器的播放歷史，並計算重複次數。"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.title, s.youtube_url, MAX(h.played_at) as last_played, COUNT(h.song_id) as play_count
        FROM play_history h
        JOIN songs s ON h.song_id = s.song_id
        WHERE h.user_id = ? AND h.guild_id = ?
        GROUP BY h.song_id
        ORDER BY last_played DESC
        LIMIT ?
    ''', (user_id, guild_id, limit))
    history = cursor.fetchall()
    conn.close()
    return history

def get_server_history(guild_id: int, limit: int = 10) -> list:
    """獲取指定伺服器的播放歷史，並計算重複次數。"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.title, s.youtube_url, h.user_id, MAX(h.played_at) as last_played, COUNT(h.song_id) as play_count
        FROM play_history h
        JOIN songs s ON h.song_id = s.song_id
        WHERE h.guild_id = ?
        GROUP BY h.song_id, h.user_id
        ORDER BY last_played DESC
        LIMIT ?
    ''', (guild_id, limit))
    history = cursor.fetchall()
    conn.close()
    return history


def get_user_top_songs(user_id: int, guild_id: int, limit: int = 20) -> list:
    """取得指定用戶在此伺服器播放次數最多的歌曲。"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        '''
        SELECT s.youtube_url, s.title, COUNT(h.song_id) as play_count
        FROM play_history h
        JOIN songs s ON h.song_id = s.song_id
        WHERE h.user_id = ? AND h.guild_id = ?
        GROUP BY h.song_id
        ORDER BY play_count DESC
        LIMIT ?
        ''',
        (user_id, guild_id, limit)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def get_guild_top_songs(guild_id: int, limit: int = 20) -> list:
    """取得伺服器整體播放次數最多的歌曲。"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        '''
        SELECT s.youtube_url, s.title, COUNT(h.song_id) as play_count
        FROM play_history h
        JOIN songs s ON h.song_id = s.song_id
        WHERE h.guild_id = ?
        GROUP BY h.song_id
        ORDER BY play_count DESC
        LIMIT ?
        ''',
        (guild_id, limit)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def get_recent_songs(guild_id: int, limit: int = 20) -> list:
    """取得伺服器最近播過的歌曲 (含 url 與 title)，用於推薦去重。"""
    conn = get_db_connection()
    cursor = conn.cursor()
    cursor.execute(
        '''
        SELECT s.youtube_url, s.title
        FROM play_history h
        JOIN songs s ON h.song_id = s.song_id
        WHERE h.guild_id = ?
        ORDER BY h.played_at DESC, h.history_id DESC
        LIMIT ?
        ''',
        (guild_id, limit)
    )
    rows = cursor.fetchall()
    conn.close()
    return rows


def _execute(sql: str, params: tuple = ()) -> list:
    conn = get_db_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
        conn.commit()
        return rows
    finally:
        conn.close()


def get_guild_settings(guild_id: int) -> sqlite3.Row | None:
    """取得伺服器設定；從未改過設定時回傳 None。"""
    rows = _execute("SELECT playlist_enabled, debug_mode FROM guild_settings WHERE guild_id = ?", (guild_id,))
    return rows[0] if rows else None


def save_guild_settings(guild_id: int, playlist_enabled: bool, debug_mode: bool | None):
    _execute(
        "INSERT OR REPLACE INTO guild_settings (guild_id, playlist_enabled, debug_mode) VALUES (?, ?, ?)",
        (guild_id, playlist_enabled, debug_mode),
    )


def save_playback_session(guild_id: int, data: str):
    _execute(
        "INSERT OR REPLACE INTO playback_sessions (guild_id, data, saved_at) VALUES (?, ?, ?)",
        (guild_id, data, int(time.time())),
    )


def load_playback_sessions() -> list:
    return _execute("SELECT guild_id, data, saved_at FROM playback_sessions")


def delete_playback_session(guild_id: int):
    _execute("DELETE FROM playback_sessions WHERE guild_id = ?", (guild_id,))


def set_quiz_channel(guild_id: int, channel_id: int, enabled: bool):
    """設定這個頻道的對話能不能用來出題；預設不行。"""
    if enabled:
        _execute("INSERT OR IGNORE INTO quiz_ai_channels (guild_id, channel_id) VALUES (?, ?)", (guild_id, channel_id))
    else:
        _execute("DELETE FROM quiz_ai_channels WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id))


def is_quiz_channel(guild_id: int, channel_id: int) -> bool:
    return bool(_execute("SELECT 1 FROM quiz_ai_channels WHERE guild_id = ? AND channel_id = ?", (guild_id, channel_id)))


def set_quiz_optout(user_id: int, opted_out: bool):
    if opted_out:
        _execute("INSERT OR IGNORE INTO quiz_optouts (user_id) VALUES (?)", (user_id,))
    else:
        _execute("DELETE FROM quiz_optouts WHERE user_id = ?", (user_id,))


def log_quiz_usage(guild_id: int, cost_usd: float):
    _execute(
        "INSERT INTO quiz_usage (guild_id, created_at, cost_usd) VALUES (?, ?, ?)",
        (guild_id, int(time.time()), cost_usd),
    )


def count_quiz_usage(guild_id: int, since: float) -> int:
    """這個伺服器從 `since`（epoch 秒）起用 AI 出題的次數。"""
    return _execute("SELECT COUNT(*) FROM quiz_usage WHERE guild_id = ? AND created_at >= ?", (guild_id, since))[0][0]


def get_quiz_cost(since: float) -> float:
    """所有伺服器從 `since`（epoch 秒）起的估計花費（美元）。"""
    return _execute("SELECT COALESCE(SUM(cost_usd), 0) FROM quiz_usage WHERE created_at >= ?", (since,))[0][0]


def get_quiz_optouts() -> set[int]:
    return {row['user_id'] for row in _execute("SELECT user_id FROM quiz_optouts")}


def backup_database(backup_dir: str, keep: int = 7) -> Path:
    """備份資料庫並只保留最新的 `keep` 份；同一天重複執行會覆蓋當天的備份。

    使用 SQLite 的 backup API，機器人寫入中也能取得完整一致的副本。先寫到暫存檔、
    檢查無誤才改名，中途失敗不會破壞既有的備份。
    """
    folder = Path(backup_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"dc_bot-{time.strftime('%Y%m%d')}.db"
    partial = target.with_suffix('.partial')
    partial.unlink(missing_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as source, closing(sqlite3.connect(partial)) as copy:
        source.backup(copy)
        result = copy.execute("PRAGMA integrity_check").fetchone()[0]
    if result != 'ok':
        raise sqlite3.DatabaseError(f"備份完整性檢查失敗：{result}")
    partial.replace(target)
    for old in sorted(folder.glob('dc_bot-*.db'))[:-keep]:
        old.unlink()
    return target
