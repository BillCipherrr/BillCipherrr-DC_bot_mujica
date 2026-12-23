# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project overview

Discord music bot ("Mujica") built with discord.py. Plays audio from 1,800+ sites via yt-dlp, supports queueing, multiple loop modes (including a history/YouTube-API-driven recommendation mode), per-guild volume/settings, play-history tracking in SQLite, and a MiniMax-powered `/tts` command. All in-code comments and user-facing strings are Traditional Chinese (zh-TW); keep new code consistent with that unless told otherwise.

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the bot (also auto-initializes the SQLite DB on first run)
python bot.py
```

A GitHub Actions workflow (`.github/workflows/lint.yml`) runs `pip install -r requirements.txt` and `ruff check .` on every push/PR to `main`, plus a `test` job that runs `pytest tests/` with a coverage floor. Run `ruff check .` locally before pushing (no separate config — uses ruff's defaults). There is no build tooling, but there is a two-layer playback verification suite (see `docs/superpowers/specs/2026-08-20-playback-verification-tooling-design.md`):

```bash
# Layer A: fast, offline logic tests (mocks discord.py/yt-dlp, no network, no token). Run this after every code change.
pip install -r requirements-dev.txt
env -u PYTHONPATH pytest tests/

# Layer B: live smoke test against a real Discord test server/voice channel and real yt-dlp/YouTube.
# Run this after upgrading yt-dlp/discord.py, or before trusting a fix that touches real playback.
# Requires VERIFY_GUILD_ID / VERIFY_VOICE_CHANNEL_ID in .env (see below).
env -u PYTHONPATH python scripts/verify_playback.py
```

Note: on machines with ROS2 sourced into the shell (`PYTHONPATH` containing `/opt/ros/...`), plain `pytest`/`python` invocations can fail with an unrelated `ModuleNotFoundError: No module named 'lark'` from pytest's plugin autoload picking up ROS's `launch_testing` package. The `env -u PYTHONPATH` prefix above works around it.

Requires FFmpeg installed on the system and an Opus shared library available (bot.py probes common paths for `libopus.so.0/1` on Linux and Homebrew paths on macOS at startup).

### Required environment variables (`.env`, loaded via python-dotenv)

- `DISCORD_TOKEN` — required; bot exits at import time if missing.
- `YOUTUBE_API_KEY` — optional; without it, the YouTube-API fallback tier of `/recommend` is disabled (history-based recommendation tiers still work).
- `MINIMAX_API_KEY` — optional; without it, `/tts` responds with an error instead of failing at startup.
- `GEMINI_API_KEY` — optional; without it, `/quiz start` responds with an error. Must be a paid-tier key: the free tier lets Google use the content, which Discord's developer policy does not allow for message content.
- `QUIZ_MODEL` / `QUIZ_MONTHLY_BUDGET_USD` — optional; model for `/quiz` (default `gemini-3.8-flash`) and its estimated monthly spending cap across all guilds (default 8).
- `YTDLP_COOKIEFILE` — optional; path to a cookies.txt for yt-dlp to access login-gated sources.
- `MUSIC_DEBUG` — optional; `true/1/yes/on` enables verbose per-guild debug logging by default (can also be toggled per-guild at runtime via `/music_debug`).
- `ALERT_WEBHOOK_URL` — optional; Discord webhook that receives operational alerts (`services/alerts.py`): repeated playback failures, cog load failures, backup failures, and recovery from a gateway outage over 5 minutes. Treat it as a secret; never log it.
- `BACKUP_DIR` — optional; where the daily SQLite backup goes (default `./backups`, newest 7 kept).
- `VERIFY_GUILD_ID` / `VERIFY_VOICE_CHANNEL_ID` — optional; only needed to run `scripts/verify_playback.py` (the live playback smoke test). Must point at a real Discord test server / voice channel the bot is already a member of.
- `VERIFY_FIXTURE_URLS` — optional; comma-separated override for `scripts/verify_playback.py`'s built-in fixture YouTube URLs.

## CI/CD and deployment

- `.github/workflows/lint.yml` (`Lint`): `ruff check .` (ruff pinned to 0.16.1) and `pytest` (Python 3.12, same as production) on every push/PR to `main`, on GitHub-hosted `ubuntu-latest`. `yt-dlp` and `discord.py` are pinned with `==` in `requirements.txt` so Dependabot opens a PR per release and the deploy's `pip install` really upgrades them; keep them pinned.
- `.github/workflows/deploy.yml` (`Deploy`): on every push to `main` (or manual dispatch), except pushes that only touch `**.md` / `docs/**` (`paths-ignore`, so doc-only commits don't restart the bot). Job `checks` (`ubuntu-latest`) runs ruff + `pytest tests/`; job `deploy` (`needs: checks`, `runs-on: self-hosted`) runs on the production host: `git fetch` (public HTTPS URL, no SSH key) → `git merge --ff-only $GITHUB_SHA` in `/home/user1/BillCipherrr-DC_bot_mujica` → `pip install -r requirements.txt` with the `DC_bot` conda env → `sudo -n systemctl restart dc-bot-mujica.service` → checks the service is active (dumps `journalctl` and fails otherwise). Failed checks mean nothing is deployed; the old version keeps running.
- Deploying restarts the bot: it disconnects for a few seconds and the in-memory state is lost, but the queue is restored from its snapshot (see Persistence below). The `deploy` job fails, rather than overwriting, if the production checkout has uncommitted changes that block a fast-forward — don't edit files directly on the host.
- Host setup that lives outside the repo (not in git): the self-hosted runner is installed at `/home/user1/actions-runner` (systemd service `actions.runner.BillCipherrr-BillCipherrr-DC_bot_mujica.*`, runs as `user1`, only default labels `self-hosted, Linux, X64`), and `/etc/sudoers.d/dc-bot-mujica-deploy` lets `user1` run exactly `systemctl restart dc-bot-mujica.service` without a password. The bot itself is the `dc-bot-mujica.service` systemd unit plus a watchdog timer (see README).
- Security: this repo is public and the runner executes on the production host with access to `.env`. Keep `deploy` triggered only by `push` to `main`/`workflow_dispatch` (never `pull_request`/`pull_request_target`), keep PR checks on GitHub-hosted runners, and keep Settings → Actions → "Require approval for all external contributors" enabled.

## Architecture

### Startup flow (`bot.py`)
- Loads `.env`, then attempts to load the Opus codec from a list of candidate library paths/names (voice playback silently breaks otherwise).
- `create_bot()` builds a fresh `commands.Bot` with an IPv4-forced `aiohttp.TCPConnector` (works around DNS/IPv6 issues) and syncs the slash-command tree in `on_ready`.
- `load_cogs()` dynamically loads every `.py` file in `cogs/` as an extension.
- `start_bot_with_retry()` wraps `bot.start()` in a manual retry loop with exponential backoff (capped at 60s), specifically to survive `ClientError`/`TimeoutError`/`GatewayNotFound`/stale-session `RuntimeError`s without crashing the process — discord.py's built-in reconnect is deliberately disabled (`reconnect=False`) because it has a known crash path in bad network conditions. A whole new `Bot` instance is created on each retry attempt.
- `database.setup_database()` runs once before the bot starts.

### Tests: keep the fakes honest
- Fakes in `tests/conftest.py` must be at least as strict as real discord.py (interactions answer once, deleted messages 404, Discord length limits, `after` fires from another thread, network calls yield). `tests/test_fakes_contract.py` runs the same scenarios against the real `discord.VoiceClient`; update both together.
- Every test automatically gets a temporary DB, no network and a clean environment. Wait with `wait_until(...)`, not fixed sleeps. Use `interaction.again()` for a second click or command.
- For a bug fix, write the failing test first (see `tests/test_regressions.py`).

### `mujica/` package (no discord.py dependency, unit-testable in isolation)
- `mujica/recommendation.py`: recommendation tiers and dedup rules. `mujica/session.py`: queue snapshot serialization.
- `mujica/state.py`: `LoopMode` enum and the `GuildState` dataclass.
- `mujica/song.py`: `Song` dataclass — a queued/current track. Fields are grouped into queued-time info (`url`, `title`, `requester`, `rec_source`), stream info filled by `apply_stream_info()` after yt-dlp resolves it, and playback-progress tracking (`start_time`, `resume_offset`, `paused_position`). Use attributes, not dict access.
- `mujica/context.py`: `PlayContext` (frozen dataclass: `guild`, `channel`, `user`) — the minimal environment the play pipeline needs. `play_next`, `_handle_after_playing`, `_retry_after_failure`, `start_disconnect_timer`, `stop_and_leave` and `PlayerView` take a `PlayContext`, not a `discord.Interaction`; build one with `PlayContext.from_interaction(interaction)` at the slash-command/button boundary. `ctx.user` is who triggered this play run: recommendations (personal-history tier) and voice reconnects follow that user. Button callbacks still use their own fresh `interaction` for `response`/`followup`.
- `mujica/ytdlp.py`: `YDL_OPTS_INFO_EXTRACT` / `YDL_OPTS_STREAM`, node runtime resolution, `build_ffmpeg_options(http_headers)`.
- `mujica/quiz.py`: quiz rules — cleaning messages and replacing members with `USER1`-style aliases (`build_transcript`), the prompt and response schema, verifying model output against the source message (`check_questions`), scoring and ranking.
- `mujica/urls.py`: `normalize_youtube_url`, `extract_video_id`, `normalize_title_for_dedup`.

### `services/` (shared by cogs, may use discord.py)
- `services/voice.py`: `connect_voice()` (joining/moving) and `ensure_can_control()` (only listeners in the bot's channel, or members with Manage Server, may use player buttons and `/leave`).
- `services/alerts.py`: `send_alert()`; never raises.
- `services/llm.py`: `generate_json()` calls Gemini and estimates its cost; the price constants match the default model. Raises `LLMError` with a user-facing message. Never log prompts or responses.

### Persistence
- `MusicCog.save_session()` snapshots the current song and queue to `playback_sessions` whenever they change; it is deleted when playback ends. On the first `on_ready`, `_restore_session()` resumes it if someone is still in the voice channel and it is under 6 hours old. Any new code that changes the queue must call `save_session()`.
- `guild_settings` stores the playlist toggle and debug override, loaded by `get_state()`.
- `GuildState.play_run` increases on every stop; `after` callbacks and retries from an older run are ignored, which prevents the bot from rejoining after Stop.

### Cog/View split
- `cogs/music.py` (`MusicCog`) owns the playback logic. Per-guild state lives in one `GuildState` dataclass per guild (`MusicCog.states: dict[int, GuildState]`, fetched via `get_state(guild_id)`): queue, loop mode, current song, volume, playlist toggle, debug override, player message/view, progress task, disconnect timer, voice/play locks, failure counter and session songs. The old accessors (`get_queue()`, `get_current_song()`, `set_loop_mode()`, …) still exist as thin wrappers. It lives in memory; only the queue snapshot, guild settings and play history are persisted (via `database.py`).
- `views/player_view.py` (`PlayerView`) renders the now-playing embed (progress bar, queue preview, requester) and defines the button interface (pause/resume, skip, loop-song, loop-queue, shuffle, recommend, stop). Button callbacks call back into the owning `MusicCog` instance passed at construction — the view and cog are tightly coupled by design.
- `views/settings_view.py` (`SettingsView`) is a minimal per-guild admin panel (currently just a playlist on/off toggle), also delegating state to `MusicCog`.
- `cogs/history.py` (`HistoryCog`) is read-only: queries `database.py` for user/server play history and renders embeds. No shared state with `MusicCog`.
- `cogs/tts.py` (`TTSCog`) is self-contained: calls the MiniMax `t2a_v2` REST API, writes the returned audio to a temp file, and plays it via `FFmpegPCMAudio` directly on the guild's voice client (does not go through the music queue). It refuses to play while music is playing, paused or loading, and hands over to the music queue when it finishes.
- `cogs/quiz.py` (`QuizCog`) + `views/quiz_view.py`: the `/quiz` game. One `QuizGame` per guild in `QuizCog.games`, in memory only, driven by one `asyncio.Task` (`_run`). It reads channel history and sends it to Gemini only when a game starts, only in channels an admin allowed (`quiz_ai_channels`), and skips members in `quiz_optouts`. `quiz_usage` enforces 5 games per guild per 24 hours and the monthly budget. Never persist or log message content; if what is sent or to whom changes, update `docs/privacy.html` first.
- `cogs/maintenance.py` (`MaintenanceCog`) backs up the database at startup and every 24 hours.

### Playback pipeline (`MusicCog`)
- `ensure_voice_connection()` (implemented by `services/voice.py`) is the single choke point for joining/moving voice channels: uses a per-guild `asyncio.Lock`, handles same-channel reuse, cross-channel move, stale-client cleanup, and a bounded retry loop. It specifically detects Discord close code 4017 (DAVE E2EE requirement) and raises a `RuntimeError` with actionable instructions rather than retrying.
- `/play` uses two distinct yt-dlp configs: `YDL_OPTS_INFO_EXTRACT` (flat extraction, playlist-aware — used just to enqueue titles/URLs) vs `YDL_OPTS_STREAM` (`noplaylist=True`, resolves the actual audio stream URL — used lazily in `play_next` right before a track plays). Playlists are queued as lightweight entries and only resolved to a real stream URL when they're about to play.
- `play_next()` is the core state machine: re-queues the current song depending on loop mode (`SONG`/`QUEUE` push back onto the queue; `RECOMMEND` fetches a new song via `get_recommendation()` when the queue empties; `NONE` just stops), resolves the stream URL, builds FFmpeg options (`build_ffmpeg_options(song.http_headers)` forwards yt-dlp's `http_headers`/User-Agent to reduce 403s), starts playback, logs the play to SQLite, and re-sends the player embed as a **new** message (deleting the old one) so it stays pinned to the bottom of the channel. The `after` playback callback re-enters `play_next()` via `asyncio.run_coroutine_threadsafe`, so this function is effectively re-entrant/recursive across track boundaries.
- `get_recommendation()` (rules in `mujica/recommendation.py`) is tiered: (1) the requester's own top-played songs in this guild, (2) the guild's overall top-played songs, (3) YouTube Data API keyword search (by song title, since `relatedToVideoId` was deprecated in 2023) — each tier filtered against a dedup set built from the current queue, current song, and the guild's last 20 played tracks (by both video ID and a normalized/lowercased title, to catch re-uploads).
- Position tracking (`get_current_position`) is computed from `time.time()` deltas against a stored `start_time`/`resume_offset` per song, not queried from the voice client — pause/resume mutate these fields directly. `update_progress` re-renders the player embed on a 10s `tasks.loop`.
- Idle auto-disconnect: `start_disconnect_timer` schedules a 300s check; if nothing is playing/paused when it fires, the bot announces and calls `stop_and_leave`.

### Database (`database.py`)
- Plain `sqlite3` (no ORM), file at `./dc_bot.db` (gitignored), a fresh connection per call (`get_db_connection()`), `row_factory = sqlite3.Row`.
- Tables: `guild_settings`, `playback_sessions` (see Persistence), `quiz_ai_channels`, `quiz_optouts` (user-wide, not per guild), `quiz_usage`, `songs` (deduped by unique `youtube_url`) and `play_history` (one row per play, FK to `songs`, stores `guild_id`/`user_id`/`played_at` epoch seconds).
- All read functions (`get_user_history`, `get_server_history`, `get_user_top_songs`, `get_guild_top_songs`, `get_recent_songs`) join through `songs` and are guild- and/or user-scoped — `/history user` is limited to the current guild too, so preserve the `guild_id`/`user_id` filters when extending queries.

### Adding a new cog
Drop a new `.py` file in `cogs/` with a module-level `async def setup(bot): await bot.add_cog(YourCog(bot))` — `load_cogs()` picks it up automatically by filename, no registration elsewhere needed.
