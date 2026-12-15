# Movie & TV Telegram Library Bot (`search_vault_tg`)

A high-performance Telegram media library management and distribution system built with Python, SQLite, and `python-telegram-bot`. The bot indexes movies, TV shows, cartoons, and collections hosted across Telegram channels and delivers them to users via Telegram's `copy_message` API (consuming zero streaming bandwidth on the host server).

---

## Architecture Overview

The system operates across two environments:
1. **Local Machine (Data & Ingestion Pipeline)**:
   - Processes chat history exports (`.json`) from source channels.
   - Identifies and normalizes filenames, episode numbers, and resolutions using heuristic regex engines (`common.py`).
   - Maintains persistent ID mappings in `library.json` and emits `data.py`.
   - Fetches poster art, overviews, ratings, and genres from TMDB offline (`tmdb_local.py`), saving to `tmdb_meta.jsonl`.
   - Deploys data or code updates to the production server via `deploy.sh`.

2. **Production Host / VM (Bot Runtime)**:
   - Runs `bot.py` as a systemd service (`moviebot.service`).
   - Uses SQLite (`library.db`) with WAL mode, memory-mapped I/O, and custom in-memory caching.
   - Serves an interactive reply-keyboard UI supporting browsing, fuzzy search, continue watching, favorites, series navigation, franchises, and filmographies.
   - Monitors live channel posts via `AUTO_INGEST` to append new files without requiring full re-exports.
   - Auto-deletes delivered files from user chats after an expiration window (`autodel_worker`).

---

## Key Files & Structure

```
├── bot.py                # Main Telegram bot application (reply keyboard UI, SQLite state, handlers)
├── common.py             # Shared parsing heuristics (resolution, codecs, episode patterns, normalization)
├── grouper.py            # Local processor for Telegram chat exports -> library.json + data.py
├── tmdb.py               # Async TMDB API client (search, credits, franchises, rate limiting)
├── tmdb_local.py         # Local offline TMDB metadata matcher (caches to tmdb_cache.json -> tmdb_meta.jsonl)
├── deploy.sh             # Deployment script (rsync/scp code and data to VM, systemctl restart)
├── moviebot.service      # systemd service definition with memory guards
├── requirements.txt      # Core Python dependencies
├── .env                  # Environment configuration and secrets (not committed)
├── data.py               # Generated Python catalog (CHANNELS, TITLES, FILES) imported by bot.py
├── library.json          # Master mapping preserving persistent file numbers and title IDs (DO NOT DELETE)
├── library.db            # SQLite runtime database (state, users, tmeta, autodel, watch history)
├── tmdb_meta.jsonl       # Pre-matched TMDB metadata (imported by bot.py on boot or /reload)
├── tmdb_cache.json       # Cache for TMDB lookups to prevent redundant API queries
├── groups.txt            # Custom grouping rules (series/collection definitions, manual range overrides)
├── titles.txt            # Audit file listing all assigned title IDs, kinds, and file ranges
├── suspects.txt          # Audit file detecting consecutive numbered files (suspected series needing names)
├── unparsed.txt          # Files the parser could not cleanly categorize
├── variants.txt          # Audit log of series name-variant merge/split decisions
└── backup_2026-12-02/    # Cold backup snapshot of previous catalogue and state
```

---

## Environment Configuration (`.env`)

Key configuration options parsed in `bot.py`:

| Variable | Description | Default / Example |
|---|---|---|
| `BOT_TOKEN` | Telegram Bot API Token | Required |
| `ADMIN_IDS` | Comma-separated Telegram User IDs with admin rights | Required |
| `ALLOWED_USERS` | Comma-separated User IDs allowed to use bot (empty = public) | Optional |
| `PROTECT_CONTENT` | Disallow forwarding or saving delivered files (`1` / `0`) | `0` |
| `DB_PATH` | Path to SQLite database | `library.db` |
| `PAGE_SIZE` | Items per page in lists (Series/Movies A-Z) | `24` |
| `RESULT_PAGE_SIZE` | Items per page for search queries | `60` |
| `AUTO_INGEST` | Automatically index new channel posts | `1` |
| `INGEST_CHANNELS` | Extra channel IDs to auto-save, comma-separated | Optional |
| `UPLOADER_IDS` | Additional user IDs permitted to forward files into the bot | Optional |
| `STORAGE_CHANNEL_ID` | Private Telegram channel ID for bot-uploaded media backup | `0` |
| `FORWARD_NUM_START` | Starting number for files added live in the bot | `100001` |
| `TMDB_API_KEY` | TMDB API v3 key | Optional |
| `TMDB_TOKEN` | TMDB API v4 Read Access Token (bearer token) | Optional |
| `TMDB_RPS` | Maximum requests per second to TMDB | `3.0` |
| `AUTO_DELETE_HOURS` | Time after which delivered files are deleted from chat (0 = never) | `24` |
| `AUTO_DELETE_ADMINS` | Whether auto-deletion applies to admins (`1` / `0`) | `0` |
| `NSFW_SESSION_HOURS` | Duration an NSFW unlock session stays active (0 = persistent) | `12` |
| `SQLITE_CACHE_MB` | RAM allocated to SQLite page cache (in MB) | `256` |
| `SQLITE_MMAP_MB` | Memory-mapped I/O limit for SQLite (in MB) | `512` |
| `CONCURRENCY` | Concurrent Telegram update handlers and HTTP pool size | `64` |

---

## Workflows & Commands

### 1. Ingesting New Channel Exports (Local Workflow)
1. Export Telegram channel history via Telegram Desktop (`Export chat history` -> JSON format, media unselected).
2. Run `grouper.py` to index new records into `library.json` and generate `data.py`:
   ```bash
   python grouper.py channel_export.json
   ```
3. (Optional) Define manual groupings or fixes in `groups.txt` or via CLI flags:
   ```bash
   python grouper.py --series 30783-30900 "Boruto" --season 1
   python grouper.py --collection 300-310 "Harry Potter Collection"
   python grouper.py --add 57 45300-45305 --season 2
   ```
4. Review generated audit files:
   - `suspects.txt`: Runs of numbered files that may need naming.
   - `unparsed.txt`: Filenames not recognized by regex rules.
   - `titles.txt`: Assigned title IDs and file count.

### 2. Matching Metadata with TMDB (Local Workflow)
Match library entries against TMDB and produce `tmdb_meta.jsonl`:
```bash
# Match new titles
python tmdb_local.py

# Retry previously unmatched titles
python tmdb_local.py --retry-none

# Faster matching (custom requests per second)
python tmdb_local.py --rps 8
```

### 3. Deploying to Production Host
Use `deploy.sh` to sync generated data or bot code to the server:
```bash
# Data update only (uploads data.py & tmdb_meta.jsonl; send /reload to the bot after)
./deploy.sh

# Code and data deployment (uploads code, updates dependencies, restarts systemd service)
./deploy.sh code

# Combined workflow (run grouper first, then TMDB match, then upload)
./deploy.sh export ch1.json
```

### 4. Running the Bot Service
```bash
# Start directly in virtual environment
source venv/bin/activate
python bot.py

# Manage systemd service
sudo systemctl status moviebot
sudo systemctl restart moviebot
sudo journalctl -u moviebot -f
```

---

## Bot Features & Commands

### User Commands
- `/start` - Launch reply-keyboard menu (Search, Browse, Series, Movies, Franchises, Filmography).
- `/help` - Navigation tips and search syntax.
- `/manual <num>` - Fetch one or more files directly by number (e.g. `123`, `100-110`, `#54`).
- `/watched`, `/unwatched` - Manage watch history.
- `/stats` - View library statistics (titles, series, movies, files, disk usage).
- `/stop` - Abort active bulk file sending.
- `/about` - Bot credits and TMDB attribution notice.

### Admin Commands
- **Data & Cache Management**:
  - `/reload` - Re-sync SQLite with updated `data.py` and `tmdb_meta.jsonl` without restarting.
  - `/export` - Export current SQLite state to `library_export.json`.
  - `/dedupe` - Deduplication tools (remove exact hash/size duplicates, keep best quality).
- **Library Organization**:
  - `/series <range> <Name>` - Group file range into a new series.
  - `/movie <range> <Name>` - Group file range into a movie entry.
  - `/collection <range> <Name>` - Group file range into a collection.
  - `/addto <T#> <range>` - Add files to an existing title.
  - `/rename <T#> <New Name>` - Rename a title.
  - `/ungroup <T#>` - Dissolve a title back into individual files.
  - `/merge <T#1> <T#2>` - Merge two titles into one.
  - `/delete <T#>` / `/restore <T#>` - Soft delete or restore titles.
  - `/lockseries <T#> <password>` / `/unlockseries <T#>` - Password protect a title.
- **Franchise & Filmography Tools**:
  - `/franchise <name>` - Create a new franchise.
  - `/fadd <fid> <section> <T#>` - Add a title to a franchise section (movies, series, seasons, extras).
  - `/fshow <fid>`, `/fmove`, `/fremove`, `/frename`, `/fdelete` - Manage franchise items.
  - `/cartoon <T#> on/off` - Toggle cartoon categorization.
- **TMDB & Metadata Overrides**:
  - `/setposter <T#> <url|tmdb_id>` - Override title poster.
  - `/setinfo <T#> <tmdb_id>` - Re-link title to a specific TMDB movie/TV ID.
  - `/tmdbstatus` - View current TMDB cache coverage.
  - `/tmdbsync` - Trigger background TMDB sync.
  - `/tmdbfix <T#> <tmdb_id>` - Force TMDB ID binding.
- **NSFW Content Control**:
  - `/nsfw <T#> on/off` - Mark/unmark title as NSFW.
  - `/nsfwscan [apply]` - Heuristic scan for adult keywords in titles.
  - `/nsfwpass <password|off>` - Set global NSFW unlock password for users.
  - `/nsfwlist` - View all titles currently marked NSFW.
- **User Management & Delivery**:
  - `/broadcast <msg>` - Send an announcement to all registered users.
  - `/users` - User count, activity stats, and optional user list download (`users.xlsx`).
  - `/ban <uid>` / `/unban <uid>` - Restrict or restore user access.
  - `/autodelete <hours>` - Adjust auto-delete timer.

---

## Technical Patterns & Performance Conventions

1. **Zero Bandwidth File Transfer**:
   - The bot must be an administrator in the source channels.
   - Files are delivered using Telegram's `copy_message` method. The host server never downloads or re-uploads video payloads.

2. **Low-Memory Streaming Architecture**:
   - `data.py` is read line-by-line using `ast.literal_eval` in `_data_lines()` to maintain a flat memory footprint (~2 MB vs. ~150 MB if imported directly).
   - Batch database inserts are committed in chunks of 2,000 records.

3. **Database Performance**:
   - SQLite WAL mode (`PRAGMA journal_mode=WAL`) and `PRAGMA synchronous=NORMAL`.
   - SQLite cache sized up to `SQLITE_CACHE_MB` (default 256 MB) and mmap sized to `SQLITE_MMAP_MB` (default 512 MB).
   - `uvloop` is automatically utilized if available on Linux.

4. **ID Stability Guarantees**:
   - `library.json` maintains the relationship between channel message identifiers (`chat_id:msg_id`) and stable integer file numbers (`num`).
   - Title IDs (`title_id`) and series numbers (`*N`, `+N`) are strictly preserved across exports.
   - User overrides (renames, locks, custom associations) in SQLite take precedence over newly imported `data.py` rows via `ON CONFLICT` update rules.
