#!/usr/bin/env python3
"""
Movie / TV library bot - reply-keyboard UI, SQLite state, data.py as the catalogue.

Setup: pip install -r requirements.txt ; copy .env.example to .env ; python bot.py
The bot must be an ADMIN of every source channel (it uses copy_message, so no re-upload,
no bandwidth on your server).
"""
import ast
import asyncio
import json
import hashlib
import hmac
import importlib
import io
import logging
import math
import os
import random
import re
import secrets
import sqlite3
import time
from collections import Counter, OrderedDict, defaultdict

import httpx
from dotenv import load_dotenv
from openpyxl import Workbook
from rapidfuzz import fuzz, process
from telegram import BotCommand, ReplyKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut
from telegram.ext import (Application, ApplicationHandlerStop, CommandHandler, ContextTypes,
                          MessageHandler, TypeHandler, filters)

from tmdb import IMG, NOTICE, TMDB
from common import NSFW_RE, QUALITY_RANK, VIDEO_EXTS, lead_number, norm, parse_episode_query, parse_name, title_key

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "")
ADMINS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}
ALLOWED = {int(x) for x in os.getenv("ALLOWED_USERS", "").replace(" ", "").split(",") if x}  # empty = everyone
PROTECT = os.getenv("PROTECT_CONTENT", "0") == "1"      # block forwarding/saving of delivered files
DB_PATH = os.getenv("DB_PATH", "library.db")
PAGE = int(os.getenv("PAGE_SIZE", "24"))
EP_PAGE = 30
RES_PAGE = int(os.getenv("RESULT_PAGE_SIZE", "60"))      # search results per keyboard page
MAX_MANUAL = 30
UPLOADERS = ADMINS | {int(x) for x in os.getenv("UPLOADER_IDS", "").replace(" ", "").split(",") if x}
AUTO_INGEST = os.getenv("AUTO_INGEST", "1") == "1"          # save new posts of your channels automatically
FWD_START = int(os.getenv("FORWARD_NUM_START", "100001"))   # file numbers for files added inside the bot
INGEST_CHANNELS = {int(x) for x in os.getenv("INGEST_CHANNELS", "").replace(" ", "").split(",") if x}
STORAGE_CHANNEL = int(os.getenv("STORAGE_CHANNEL_ID", "0") or 0)   # private channel where uploads are kept safe
TMDB_API_KEY = os.getenv("TMDB_API_KEY", "")
TMDB_TOKEN = os.getenv("TMDB_TOKEN", "")                    # v4 "read access token" (either one works)
TMDB_RPS = float(os.getenv("TMDB_RPS", "3"))                # requests per second for the background matcher
AUTO_DELETE_HOURS = float(os.getenv("AUTO_DELETE_HOURS", "24"))   # delivered files vanish after this long (0 = never)
AUTO_DELETE_ADMINS = os.getenv("AUTO_DELETE_ADMINS", "0") == "1"
NSFW_HOURS = float(os.getenv("NSFW_SESSION_HOURS", "12"))   # NSFW mode switches itself off after this long (0 = never)
TMDB_META_PATH = os.getenv("TMDB_META_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "tmdb_meta.jsonl"))
DATA_PATH = os.getenv("DATA_PATH", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data.py"))
SQLITE_CACHE_MB = int(os.getenv("SQLITE_CACHE_MB", "256"))   # SQLite page cache kept in RAM
SQLITE_MMAP_MB = int(os.getenv("SQLITE_MMAP_MB", "512"))    # memory-mapped reads for the database file
CONCURRENCY = int(os.getenv("CONCURRENCY", "64"))           # updates handled in parallel
BURST_DELAY = 2                                              # seconds of silence before the "saved" summary

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("bot")
logging.getLogger("httpx").setLevel(logging.WARNING)

# ===================================================================== buttons
BTN_HOME, BTN_BACK = "🏠 Home", "⬅️ Back"
BTN_NEXT, BTN_PREV = "Next ➡️", "⬅️ Prev"
BTN_SEARCH, BTN_RAND_S, BTN_RAND_M = "🔎 Search", "🎲 Random Series", "🎲 Random Movie"
BTN_SERIES, BTN_MOVIES = "📺 Series A-Z", "🎬 Movies A-Z"
BTN_CONT, BTN_FAVS, BTN_RECENT = "▶️ Continue", "⭐ Favorites", "🆕 Recently Added"
BTN_MANUAL, BTN_STATS = "🔢 Manual", "📊 Stats"
BTN_ADMIN, BTN_BROADCAST = "🛠 Admin", "📢 Broadcast"
BTN_DEDUPE, BTN_USERS, BTN_RELOAD = "🧹 Dedupe", "👥 Users", "🔄 Reload data"
BTN_DD_STRICT, BTN_DD_BEST, BTN_DD_LIST = "🧹 Remove exact duplicates", "🧹 Keep only best quality", "📄 Show list"
BTN_FAV, BTN_UNFAV = "⭐ Favorite", "💔 Unfavorite"
BTN_LOCK, BTN_UNLOCK, BTN_RENAME, BTN_DELTITLE = "🔒 Lock", "🔓 Unlock", "✏️ Rename", "🗑 Delete"
BTN_SEND_SEASON, BTN_MARK_SEASON, BTN_UNMARK_SEASON = "📦 Send season", "✅ Season watched", "↩️ Season unwatched"
BTN_CONFIRM, BTN_CANCEL, BTN_SEND_BC = "✅ Confirm", "❌ Cancel", "✅ Send broadcast"
BTN_ALL_CHAT = "📃 List all in chat"
BTN_NEEDS, BTN_UNNAMED = "📛 Needs naming", "❓ Unnamed files"
BTN_CARTOONS, BTN_FRANCHISES = "🎨 Cartoons", "🎞 Franchises"
BTN_FILMO, BTN_FILMO_SEARCH = "🎬🎭 Filmography", "➕ Search performer"
BTN_F_ADD, BTN_F_RENAME, BTN_F_DEL, BTN_F_POSTER = "➕ How to add", "✏️ Rename franchise", "🗑 Delete franchise", "🖼 Franchise poster"
BTN_F_SEASON, BTN_F_COLL = "➕ Add a season", "🗂 Add a collection"
BTN_TO_CARTOON, BTN_TO_NORMAL = "🎨 To cartoons", "📺 To normal"
BTN_META = "🖼 Poster/info"
BTN_BROWSE, BTN_NSFW_ON, BTN_NSFW_OFF = "🎭 Browse", "🔞 NSFW: ON", "🔞 NSFW: OFF"

ADMIN_ONLY = {BTN_F_ADD, BTN_F_RENAME, BTN_F_DEL, BTN_F_POSTER, BTN_F_SEASON, BTN_F_COLL, BTN_TO_CARTOON, BTN_TO_NORMAL, BTN_META, BTN_NEEDS, BTN_UNNAMED, BTN_ADMIN, BTN_BROADCAST, BTN_DEDUPE, BTN_USERS, BTN_RELOAD, BTN_DD_STRICT, BTN_DD_BEST,
              BTN_DD_LIST, BTN_LOCK, BTN_UNLOCK, BTN_RENAME, BTN_DELTITLE, BTN_SEND_BC}


def kb(rows):
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)


def chunk(lst, n):
    return [lst[i:i + n] for i in range(0, len(lst), n)]


def is_admin(uid):
    return uid in ADMINS


def main_rows(uid):
    rows = [[BTN_SEARCH, BTN_RAND_S, BTN_RAND_M],
            [BTN_SERIES, BTN_MOVIES, BTN_BROWSE],
            [BTN_CARTOONS, BTN_FRANCHISES, BTN_FILMO],
            [BTN_CONT, BTN_FAVS, BTN_RECENT],
            [BTN_MANUAL, BTN_STATS, BTN_NSFW_ON if nsfw_on(uid) else BTN_NSFW_OFF]]
    if is_admin(uid):
        rows.append([BTN_BROADCAST, BTN_ADMIN])
    return rows


# ===================================================================== database
def _dict_factory(cur, row):
    return {d[0]: row[i] for i, d in enumerate(cur.description)}


db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = _dict_factory
db.execute("PRAGMA journal_mode=WAL")
db.execute("PRAGMA synchronous=NORMAL")
db.execute(f"PRAGMA cache_size=-{SQLITE_CACHE_MB * 1024}")
db.execute(f"PRAGMA mmap_size={SQLITE_MMAP_MB * 1024 * 1024}")
db.execute("PRAGMA temp_store=MEMORY")


def q(sql, args=()):
    return db.execute(sql, args).fetchall()


def x(sql, args=()):
    cur = db.execute(sql, args)
    db.commit()
    return cur


SCHEMA = """
CREATE TABLE IF NOT EXISTS titles(id INTEGER PRIMARY KEY, kind TEXT, name TEXT, year INTEGER,
    renamed INTEGER DEFAULT 0, pw_hash TEXT, added INTEGER);
CREATE TABLE IF NOT EXISTS files(num INTEGER PRIMARY KEY, title_id INTEGER, season INTEGER, episode INTEGER,
    episode_end INTEGER, chat_id INTEGER, msg_id INTEGER, size INTEGER, quality TEXT, lang TEXT, orig_name TEXT,
    deleted INTEGER DEFAULT 0, missing INTEGER DEFAULT 0, downloads INTEGER DEFAULT 0, added INTEGER);
CREATE INDEX IF NOT EXISTS ix_files_title ON files(title_id, season, episode);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, username TEXT, joined INTEGER, last_seen INTEGER,
    banned INTEGER DEFAULT 0, blocked INTEGER DEFAULT 0, last_file INTEGER);
CREATE TABLE IF NOT EXISTS watched(user_id INTEGER, num INTEGER, ts INTEGER, PRIMARY KEY(user_id, num));
CREATE TABLE IF NOT EXISTS favs(user_id INTEGER, title_id INTEGER, PRIMARY KEY(user_id, title_id));
CREATE TABLE IF NOT EXISTS unlocks(user_id INTEGER, title_id INTEGER, PRIMARY KEY(user_id, title_id));
CREATE TABLE IF NOT EXISTS sent(user_id INTEGER, num INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, val TEXT);
"""
db.executescript(SCHEMA)


def _migrate():
    fcols = {r["name"] for r in q("PRAGMA table_info(files)")}
    for c, ddl in (("ovr", "INTEGER DEFAULT 0"), ("g_title_id", "INTEGER"), ("g_season", "INTEGER"),
                   ("g_episode", "INTEGER"), ("g_episode_end", "INTEGER")):
        if c not in fcols:
            db.execute(f"ALTER TABLE files ADD COLUMN {c} {ddl}")
    for c, ddl in (("file_id", "TEXT"), ("file_uid", "TEXT"), ("ftype", "TEXT"), ("src", "TEXT")):
        if c not in fcols:
            db.execute(f"ALTER TABLE files ADD COLUMN {c} {ddl}")
    db.execute("CREATE INDEX IF NOT EXISTS ix_files_uid ON files(file_uid)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_files_msg ON files(chat_id, msg_id)")
    if "snum" not in {r["name"] for r in q("PRAGMA table_info(titles)")}:
        db.execute("ALTER TABLE titles ADD COLUMN snum INTEGER")
    if "nsfw" not in {r["name"] for r in q("PRAGMA table_info(titles)")}:
        db.execute("ALTER TABLE titles ADD COLUMN nsfw INTEGER DEFAULT 0")
    ucols = {r["name"] for r in q("PRAGMA table_info(users)")}
    for c, ddl in (("nsfw", "INTEGER DEFAULT 0"), ("nsfw_since", "INTEGER")):
        if c not in ucols:
            db.execute(f"ALTER TABLE users ADD COLUMN {c} {ddl}")
    db.execute("CREATE TABLE IF NOT EXISTS tmeta(title_id INTEGER PRIMARY KEY, tmdb_id INTEGER, media TEXT, name TEXT, "
               "poster TEXT, overview TEXT, rating REAL, votes INTEGER, year INTEGER, status TEXT, fetched INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS tgenre(title_id INTEGER, genre TEXT, PRIMARY KEY(title_id, genre))")
    db.execute("CREATE INDEX IF NOT EXISTS ix_tgenre_g ON tgenre(genre)")
    db.execute("CREATE TABLE IF NOT EXISTS autodel(chat_id INTEGER, msg_id INTEGER, due INTEGER)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_autodel_due ON autodel(due)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_files_title_del ON files(title_id, deleted, season, episode)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_files_src ON files(src)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_titles_kind ON titles(kind)")
    if "cartoon" not in {r["name"] for r in q("PRAGMA table_info(titles)")}:
        db.execute("ALTER TABLE titles ADD COLUMN cartoon INTEGER DEFAULT 0")
    db.execute("CREATE TABLE IF NOT EXISTS franchises(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, kind TEXT, "
               "nsfw INTEGER DEFAULT 0, poster TEXT, overview TEXT, added INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS fitems(id INTEGER PRIMARY KEY AUTOINCREMENT, fid INTEGER, section TEXT, pos INTEGER, "
               "label TEXT, title_id INTEGER, season INTEGER, nums TEXT)")
    db.execute("CREATE INDEX IF NOT EXISTS ix_fitems_f ON fitems(fid, section, pos)")
    db.execute("CREATE TABLE IF NOT EXISTS person(id INTEGER PRIMARY KEY, name TEXT, tmdb_pid INTEGER, "
               "credits TEXT, fetched INTEGER)")
    if "photo" not in {r["name"] for r in q("PRAGMA table_info(person)")}:
        db.execute("ALTER TABLE person ADD COLUMN photo TEXT")
        db.execute("UPDATE person SET fetched=0")
    db.execute("CREATE INDEX IF NOT EXISTS ix_tmeta_tmdb ON tmeta(tmdb_id, media)")
    db.execute("UPDATE files SET g_title_id=title_id, g_season=season, g_episode=episode, "
               "g_episode_end=episode_end WHERE g_title_id IS NULL")
    db.commit()


def assign_numbers():
    """*N for every series, +N for every collection. Assigned once and never reused
    (A-Z the first time, afterwards in order of arrival)."""
    for kind in ("series", "collection"):
        top = q("SELECT MAX(snum) m FROM titles WHERE kind=?", (kind,))[0]["m"] or 0
        rows = q("SELECT t.id, t.name FROM titles t WHERE t.kind=? AND t.snum IS NULL AND EXISTS "
                 "(SELECT 1 FROM files f WHERE f.title_id=t.id AND f.deleted=0)", (kind,))
        rows.sort(key=(lambda r: norm(r["name"])) if top == 0 else (lambda r: r["id"]))
        with db:
            for i, r in enumerate(rows, top + 1):
                db.execute("UPDATE titles SET snum=? WHERE id=?", (i, r["id"]))
    invalidate()


_migrate()

CHANNELS = {}


_TITLE_UPSERT = ("INSERT INTO titles(id,kind,name,year,added) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
                 "kind=excluded.kind, year=excluded.year, "
                 "name=CASE WHEN titles.renamed=1 THEN titles.name ELSE excluded.name END")
_FILE_UPSERT = ("INSERT INTO files(num,title_id,season,episode,episode_end,g_title_id,g_season,g_episode,g_episode_end,"
                "chat_id,msg_id,size,quality,lang,orig_name,added) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(num) DO UPDATE SET g_title_id=excluded.g_title_id, g_season=excluded.g_season, "
                "g_episode=excluded.g_episode, g_episode_end=excluded.g_episode_end, "
                "title_id=CASE WHEN files.ovr=1 THEN files.title_id ELSE excluded.title_id END, "
                "season=CASE WHEN files.ovr=1 THEN files.season ELSE excluded.season END, "
                "episode=CASE WHEN files.ovr=1 THEN files.episode ELSE excluded.episode END, "
                "episode_end=CASE WHEN files.ovr=1 THEN files.episode_end ELSE excluded.episode_end END, "
                "chat_id=excluded.chat_id, msg_id=excluded.msg_id, size=excluded.size, quality=excluded.quality, "
                "lang=excluded.lang, orig_name=excluded.orig_name")


def _data_lines(path):
    """stream data.py one line at a time. (Importing the 7 MB file needs ~150 MB of RAM; this needs ~2 MB.)
    yields ('generated', int) ('channels', dict) ('titles', tuple) ('files', tuple)"""
    section, buf = None, []
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("GENERATED ="):
                yield "generated", int(line.split("=", 1)[1])
            elif line.startswith("CHANNELS ="):
                section, buf = "channels", [line.split("=", 1)[1]]
            elif section == "channels":
                if line.startswith("# (id, kind") or line.startswith("TITLES ="):
                    yield "channels", ast.literal_eval("".join(buf).strip())
                    section = "titles" if line.startswith("TITLES =") else None
                else:
                    buf.append(line)
            elif line.startswith("TITLES = ["):
                section = "titles"
            elif line.startswith("FILES = ["):
                section = "files"
            elif line.startswith("]"):
                section = None
            elif section in ("titles", "files"):
                s = line.strip().rstrip(",")
                if s:
                    yield section, ast.literal_eval(s)


def sync_data(force=False):
    """Import data.py (written by grouper.py) into SQLite. Renames / deletes / locks / hand-grouping are preserved."""
    if not os.path.exists(DATA_PATH):
        raise ImportError(DATA_PATH)
    gen, channels = None, {}
    for kind, v in _data_lines(DATA_PATH):                 # header only: stop as soon as the channels are read
        if kind == "generated":
            gen = v
        elif kind == "channels":
            channels = v
            break
    CHANNELS.clear()
    CHANNELS.update(channels)
    cur = q("SELECT val FROM meta WHERE key='generated'")
    if not force and cur and cur[0]["val"] == str(gen):
        return False
    now = int(time.time())
    mine = {(r["chat_id"], r["msg_id"]) for r in q("SELECT chat_id, msg_id FROM files WHERE src IN ('fwd','chan') AND msg_id IS NOT NULL")}
    mynums = {r["num"] for r in q("SELECT num FROM files WHERE src IN ('fwd','chan')")}
    nt = nf = skipped = 0
    tb, fb = [], []
    with db:
        for kind, v in _data_lines(DATA_PATH):
            if kind == "titles":
                tb.append((v[0], v[1], v[2], v[3], now))
                nt += 1
            elif kind == "files":
                if (v[5], v[6]) in mine or v[0] in mynums:
                    skipped += 1
                    continue
                fb.append((v[0], v[1], v[2], v[3], v[4], v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], v[10], now))
                nf += 1
            else:
                continue
            if len(tb) >= 2000:
                db.executemany(_TITLE_UPSERT, tb)
                tb.clear()
            if len(fb) >= 2000:
                db.executemany(_FILE_UPSERT, fb)
                fb.clear()
        if tb:
            db.executemany(_TITLE_UPSERT, tb)
        if fb:
            db.executemany(_FILE_UPSERT, fb)
        db.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('generated',?)", (str(gen),))
    if skipped:
        log.info("data.py: %d file(s) skipped because the bot already saved them itself", skipped)
    assign_numbers()
    log.info("data.py imported: %d titles, %d files", nt, nf)
    return True


# ===================================================================== search + title cache
KIND_GROUPS = {"series": {"series"}, "movie": {"movie", "collection"}}


def kind_ok(r, kind):
    return not kind or r["kind"] in KIND_GROUPS.get(kind, {kind})


class SearchIndex:
    def __init__(self, rows):
        self.rows = rows
        self.norms = [r["nk"] for r in rows]
        self.tokens = [n.split() for n in self.norms]
        self.pref = defaultdict(set)                       # first 1-3 letters of every word -> titles that have such a word
        for i, toks in enumerate(self.tokens):
            for tk in toks:
                for k in (1, 2, 3):
                    self.pref[tk[:k]].add(i)

    def _all_prefix(self, i, qt):
        toks = self.tokens[i]
        return all(any(t.startswith(w) for t in toks) for w in qt)

    def search(self, query, kind=None, limit=5000):
        qn = norm(query)
        if not qn or not self.rows:
            return []
        if len(qn) < 3:
            return [r for r in self.rows if kind_ok(r, kind)][:200]
        qt = qn.split()
        cand, full, wide = {}, set(), set()
        for _n, score, i in process.extract(qn, self.norms, scorer=fuzz.WRatio, limit=1500, score_cutoff=62):
            cand[i] = score                                           # typo-tolerant candidates
        pool = None
        for w in qt:                                                   # EVERY title containing all the words
            s = self.pref.get(w[:3], set())
            pool = s if pool is None else pool & s
        for i in (pool or ()):
            if self._all_prefix(i, qt):
                full.add(i)
                cand.setdefault(i, 70)
        if len(full) < 8 and len(qt) > 1:                              # few hits: also titles having ANY word
            anyp = set()
            for w in qt:
                if len(w) >= 3:
                    anyp |= self.pref.get(w[:3], set())
            for i in anyp:
                toks = self.tokens[i]
                if i not in cand and any(len(w) >= 3 and any(t.startswith(w) for t in toks) for w in qt):
                    cand[i] = 55
                    wide.add(i)
        out = []
        for i, base in cand.items():
            r = self.rows[i]
            if not kind_ok(r, kind):
                continue
            n, s = self.norms[i], base
            if n == qn:
                s += 80
            elif n.startswith(qn):
                s += 45
            elif qn in n:
                s += 25
            if i in full:
                s += 30
            s += min(r["n"], 60) * 0.05                                # tiny popularity tiebreak
            out.append((s, i))
        if not out:
            return []
        out.sort(reverse=True)
        top = out[0][0]
        res, seen = [], set()
        for s, i in out:
            r = self.rows[i]
            if (i in full or i in wide or s >= top * 0.6) and r["id"] not in seen:
                seen.add(r["id"])
                res.append(r)
                if len(res) >= limit:
                    break
        return res


_cache = {}
TITLE_Q = ("SELECT t.id,t.kind,t.name,t.year,t.pw_hash,t.snum,t.nsfw,t.cartoon,COUNT(f.num) n,"
           "COUNT(DISTINCT f.season*10000+f.episode) eps, MAX(f.num) last "
           "FROM titles t JOIN files f ON f.title_id=t.id AND f.deleted=0 GROUP BY t.id")


def invalidate():
    _cache.clear()


def all_titles():
    if "all" not in _cache:
        rows = q(TITLE_Q)
        for r in rows:
            r["nk"] = norm(r["name"])
            if r["kind"] != "series":
                r["eps"] = r["n"]
        rows.sort(key=lambda r: r["nk"])
        _cache["all"] = rows
        _cache["by_id"] = {r["id"]: r for r in rows}
        _cache["by_snum"] = {(r["kind"], r["snum"]): r for r in rows if r.get("snum")}
        alias = []
        for f in q("SELECT f.title_id, f.orig_name FROM files f JOIN titles t ON t.id=f.title_id "
                   "WHERE t.kind='collection' AND f.deleted=0"):
            parent = _cache["by_id"].get(f["title_id"])
            if not parent or parent["name"].startswith("\u26a0"):
                continue
            p = parse_name(f["orig_name"] or "")
            if p["title"] != "Unknown":
                alias.append(dict(parent, nk=norm(p["title"] + (f" {p['year']}" if p["year"] else ""))))
        _cache["index"] = SearchIndex(rows + alias)
    return _cache["all"]


def title_by_id(tid):
    all_titles()
    return _cache["by_id"].get(tid)


def search_titles(query, kind=None):
    all_titles()
    return _cache["index"].search(query, kind)


def letter_of(r):
    c = r["nk"][:1]
    return c.upper() if c.isascii() and c.isalpha() else "#"


# ===================================================================== helpers
def fmt_size(n):
    if not n:
        return ""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB", "MB") else f"{n:.2f} {unit}"
        n /= 1024


FILE_Q = ("SELECT f.*, t.name tname, t.kind, t.year ty, t.pw_hash, t.nsfw FROM files f "
          "JOIN titles t ON t.id=f.title_id ")


def get_file(num):
    r = q(FILE_Q + "WHERE f.num=? AND f.deleted=0", (num,))
    return r[0] if r else None


def ep_tag(f):
    s, e, e2 = f["season"], f["episode"], f["episode_end"]
    if not e:
        return f"S{s:02d} (full season)"
    return f"S{s:02d}E{e:02d}" + (f"-E{e2:02d}" if e2 else "")


def file_caption(f):
    if f["kind"] == "series":
        head = f"📺 {f['tname']} · {ep_tag(f)}"
    elif f["kind"] == "collection":
        p = parse_name(f["orig_name"] or "")
        head = f"🎬 {p['title']}" + (f" ({p['year']})" if p["year"] else "") + f"\n🗂 {f['tname']}"
    else:
        head = f"🎬 {f['tname']}" + (f" ({f['ty']})" if f["ty"] else "")
    meta = " · ".join(v for v in (f["quality"], f["lang"], fmt_size(f["size"])) if v)
    return head + (f"\n{meta}" if meta else "") + f"\n#{f['num']}"


def collection_label(f):
    p = parse_name(f["orig_name"] or "")
    name = p["title"] + (f" ({p['year']})" if p["year"] else "")
    name = name if len(name) <= 36 else name[:35] + "…"
    meta = " · ".join(v for v in (p["quality"] or f["quality"], fmt_size(f["size"])) if v)
    return f"🎞 {name} · {meta} · #{f['num']}" if meta else f"🎞 {name} · #{f['num']}"


def variant_label(f):
    if f.get("kind") == "collection":
        return collection_label(f)
    meta = " · ".join(v for v in (f["quality"] or "?", fmt_size(f["size"]), f["lang"]) if v)
    return f"📥 {meta} · #{f['num']}"


def best_variant(files):
    return max(files, key=lambda f: (QUALITY_RANK.get(f["quality"], -1), f["size"] or 0, -f["num"]))


def locked_for(uid, t):
    if not t or not t.get("pw_hash") or is_admin(uid):
        return False
    return not q("SELECT 1 FROM unlocks WHERE user_id=? AND title_id=?", (uid, t["id"]))


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(8)
    return f"{salt}${hashlib.pbkdf2_hmac('sha256', pw.encode(), salt.encode(), 100_000).hex()}"


def check_pw(pw, stored):
    return hmac.compare_digest(hash_pw(pw, stored.split("$")[0]), stored)


def parse_nums(args):
    nums = []
    for tok in " ".join(args).replace(",", " ").split():
        try:
            if "-" in tok:
                a, b = tok.split("-", 1)
                a, b = int(a), int(b)
                if 0 < a <= b and b - a < 5000:
                    nums.extend(range(a, b + 1))
            else:
                nums.append(int(tok.lstrip("#")))
        except ValueError:
            continue
    return nums


def ids_in(nums):
    return ",".join(str(int(n)) for n in nums)


def set_deleted(nums, flag):
    for i in range(0, len(nums), 500):
        part = nums[i:i + 500]
        x(f"UPDATE files SET deleted=? WHERE num IN ({ids_in(part)})", (flag,))
    invalidate()


def mark_watched(uid, nums, flag=True):
    now = int(time.time())
    with db:
        for i in range(0, len(nums), 500):
            part = nums[i:i + 500]
            if flag:
                db.executemany("INSERT OR IGNORE INTO watched(user_id,num,ts) VALUES(?,?,?)",
                               [(uid, n, now) for n in part])
            else:
                db.execute(f"DELETE FROM watched WHERE user_id=? AND num IN ({ids_in(part)})", (uid,))


async def reply(update, text, rows=None):
    await update.effective_message.reply_text(text[:4000], reply_markup=kb(rows) if rows else None)


def touch_user(u):
    now = int(time.time())
    x("INSERT INTO users(id,name,username,joined,last_seen) VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET "
      "name=excluded.name, username=excluded.username, last_seen=excluded.last_seen, blocked=0",
      (u.id, u.full_name, u.username, now, now))


# ===================================================================== sending files
async def send_file(ctx, uid, f):
    cap, sent = file_caption(f), None
    secs = autodel_secs() if (AUTO_DELETE_ADMINS or not is_admin(uid)) else 0
    if secs:
        h = secs / 3600
        cap += f"\n🗑 Auto-deletes in {h:g} h — forward it to Saved Messages to keep it."
    for _ in range(2):
        try:
            if f.get("file_id"):
                if f.get("ftype") == "video":
                    sent = await ctx.bot.send_video(chat_id=uid, video=f["file_id"], caption=cap,
                                                    protect_content=PROTECT, supports_streaming=True)
                else:
                    sent = await ctx.bot.send_document(chat_id=uid, document=f["file_id"], caption=cap,
                                                       protect_content=PROTECT)
            else:
                sent = await ctx.bot.copy_message(chat_id=uid, from_chat_id=f["chat_id"], message_id=f["msg_id"],
                                                  caption=cap, protect_content=PROTECT)
            break
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except BadRequest as e:
            log.warning("copy failed for #%s: %s", f["num"], e)
            x("UPDATE files SET missing=1 WHERE num=?", (f["num"],))
            msg = "⚠️ That file is no longer available."
            if is_admin(uid):
                msg += f"\n(admin: {e.message} - is the bot an admin of channel {f['chat_id']}?)"
            return False, msg
        except Forbidden:
            return False, "⚠️ I can't message you."
    else:
        return False, "⚠️ Telegram is rate-limiting me, try again in a moment."
    now = int(time.time())
    mid = getattr(sent, "message_id", None)
    if secs and mid:
        x("INSERT INTO autodel(chat_id,msg_id,due) VALUES(?,?,?)", (uid, mid, now + secs))
    x("UPDATE files SET downloads=downloads+1 WHERE num=?", (f["num"],))
    x("INSERT INTO sent(user_id,num,ts) VALUES(?,?,?)", (uid, f["num"], now))
    x("UPDATE users SET last_file=? WHERE id=?", (f["num"], uid))
    ctx.user_data["last"] = f["num"]
    return True, ""


async def deliver(update, ctx, num, mark=False):
    uid = update.effective_user.id
    f = get_file(num)
    if not f:
        return await reply(update, f"❌ No file #{num}.")
    if f.get("nsfw") and not nsfw_on(uid):
        return await reply(update, f"❌ No file #{num}.")
    if locked_for(uid, f):
        return await reply(update, f"🔒 “{f['tname']}” is password protected. Open it from the menu to unlock.")
    ok, err = await send_file(ctx, uid, f)
    if not ok:
        await reply(update, err)
    elif mark:
        mark_watched(uid, [num])


# ===================================================================== navigation core
RENDER = {}
PAGED = {"list", "results", "recent", "favs", "cont", "season", "files", "gres", "flist", "franchise", "frange",
         "filmo_letter", "filmo_person"}


def view(name):
    def deco(fn):
        RENDER[name] = fn
        return fn
    return deco


async def go(update, ctx, v, push=True):
    ud = ctx.user_data
    st = ud.setdefault("stack", [])
    if push and (not st or st[-1] != v):
        st.append(v)
    ud["view"] = v
    await RENDER[v[0]](update, ctx, *v[1:])


async def home(update, ctx):
    ud = ctx.user_data
    for k in ("state", "stack", "map", "view", "pending", "cur_title", "bc", "dd", "pw_title", "card_tid"):
        ud.pop(k, None)
    await reply(update, "🏠 Main menu", main_rows(update.effective_user.id))


async def back(update, ctx):
    st = ctx.user_data.setdefault("stack", [])
    if st:
        st.pop()
    if st:
        await go(update, ctx, st[-1], push=False)
    else:
        await home(update, ctx)


async def paginate(update, ctx, delta):
    ud = ctx.user_data
    v = ud.get("view")
    if not v or v[0] not in PAGED:
        return
    nv = v[:-1] + (max(0, v[-1] + delta),)
    st = ud.setdefault("stack", [])
    if st:
        st[-1] = nv
    await go(update, ctx, nv, push=False)


def title_label(t, used):
    icon = "🔒" if t["pw_hash"] else {"series": "📺", "collection": "🗂"}.get(t["kind"], "🎬")
    name = t["name"] if len(t["name"]) <= 34 else t["name"][:33] + "…"
    if t["kind"] == "series":
        lab = f"{icon} {name} · {ref(t)} · {t['eps']} ep"
    elif t["kind"] == "collection":
        lab = f"{icon} {name} · {ref(t)} · {t['n']} movies"
    else:
        yr = f" ({t['year']})" if t["year"] and str(t["year"]) not in name else ""
        lab = f"{icon} {name}{yr}" + (f" · {t['n']} files" if t["n"] > 1 else "")
    if t.get("rating"):
        lab += f" ⭐{t['rating']:.1f}"
    if lab in used:
        lab += f" #{t['id']}"
    used.add(lab)
    return lab


def nav_rows(page, pages):
    row = ([BTN_PREV] if page > 0 else []) + ([BTN_NEXT] if page < pages - 1 else [])
    return [row] if row else []


async def show_titles(update, ctx, items, page, header, empty="Nothing here yet.", size=PAGE, extra=None):
    ud = ctx.user_data
    if not items:
        return await reply(update, empty, [[BTN_BACK, BTN_HOME]])
    pages = max(1, math.ceil(len(items) / size))
    page = min(max(page, 0), pages - 1)
    used, ud["map"], rows = set(), {}, []
    ud.pop("card_tid", None)
    for t in items[page * size:(page + 1) * size]:
        if t.get("_f"):                                           # a franchise in the results
            f = t["_f"]
            lab = f"{F_ICON[f['kind']]} {f['name'][:34]} · {f['n']} items"
            if lab in used:
                lab += f" F#{f['id']}"
            used.add(lab)
            ud["map"][lab] = ("franchise", f["id"])
        else:
            lab = title_label(t, used)
            ud["map"][lab] = ("title", t["id"])
        rows.append([lab])
    rows += nav_rows(page, pages)
    rows += extra or []
    rows.append([BTN_BACK, BTN_HOME])
    await reply(update, f"{header}\nPage {page + 1}/{pages}", rows)


# ===================================================================== views
@view("letters")
async def render_letters(update, ctx, kind):
    ud = ctx.user_data
    cnt = Counter(letter_of(r) for r in sfw(all_titles(), update.effective_user.id) if kind_ok(r, kind) and not r.get("cartoon"))
    letters = sorted(cnt, key=lambda c: (c == "#", c))
    ud["map"], btns = {}, []
    for c in letters:
        lab = f"{c} ({cnt[c]})"
        ud["map"][lab] = ("letter", kind, c)
        btns.append(lab)
    icon = "📺 Series" if kind == "series" else "🎬 Movies"
    await reply(update, f"{icon} A-Z — {sum(cnt.values())} titles. Pick a letter:",
                chunk(btns, 4) + [[BTN_BACK, BTN_HOME]])


@view("list")
async def render_list(update, ctx, kind, letter, page):
    items = [r for r in sfw(all_titles(), update.effective_user.id) if kind_ok(r, kind) and not r.get("cartoon") and letter_of(r) == letter]
    icon = "📺" if kind == "series" else "🎬"
    await show_titles(update, ctx, items, page, f"{icon} “{letter}” — {len(items)} titles")


@view("results")
async def render_results(update, ctx, query, kind, page):
    items = search_franchises(query, kind, update.effective_user.id) + sfw(search_titles(query, kind), update.effective_user.id)
    await show_titles(update, ctx, items, page, f"🔎 “{query}” — {len(items)} results",
                      empty=f"😕 Nothing found for “{query}”.\nTry fewer words, e.g. just the main name.",
                      size=RES_PAGE, extra=[[BTN_ALL_CHAT]] if len(items) > 1 else None)


@view("recent")
async def render_recent(update, ctx, page):
    items = sorted(sfw(all_titles(), update.effective_user.id), key=lambda r: r["last"], reverse=True)[:200]
    await show_titles(update, ctx, items, page, "🆕 Recently added")


@view("favs")
async def render_favs(update, ctx, page):
    ids = [r["title_id"] for r in q("SELECT title_id FROM favs WHERE user_id=?", (update.effective_user.id,))]
    items = sorted(sfw([title_by_id(i) for i in ids if title_by_id(i)], update.effective_user.id), key=lambda r: r["nk"])
    await show_titles(update, ctx, items, page, "⭐ Your favorites",
                      empty="No favorites yet — open a title and press ⭐ Favorite.")


def next_unwatched(uid, tid):
    files = q("SELECT * FROM files WHERE title_id=? AND deleted=0 AND episode>0 ORDER BY season, episode, num", (tid,))
    wset = {r["num"] for r in q("SELECT w.num FROM watched w JOIN files f ON f.num=w.num "
                                "WHERE w.user_id=? AND f.title_id=?", (uid, tid))}
    done = {(f["season"], f["episode"]) for f in files if f["num"] in wset}
    groups = OrderedDict()
    for f in files:
        groups.setdefault((f["season"], f["episode"]), []).append(f)
    for k, g in groups.items():
        if k not in done:
            return best_variant(g)
    return None


@view("cont")
async def render_cont(update, ctx, page):
    uid, ud = update.effective_user.id, ctx.user_data
    rows = q("SELECT f.title_id tid, MAX(w.ts) ts FROM watched w JOIN files f ON f.num=w.num "
             "JOIN titles t ON t.id=f.title_id WHERE w.user_id=? AND t.kind='series' "
             "GROUP BY f.title_id ORDER BY ts DESC LIMIT 100", (uid,))
    items = []
    for r in rows:
        t, nxt = title_by_id(r["tid"]), None
        if t and t.get("nsfw") and not nsfw_on(uid):
            t = None
        if t:
            nxt = next_unwatched(uid, r["tid"])
        if nxt:
            items.append((t, nxt))
    if not items:
        return await reply(update, "Nothing to continue yet.\nMark episodes with /watched or the season buttons.",
                           [[BTN_BACK, BTN_HOME]])
    pages = max(1, math.ceil(len(items) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], btns = {}, []
    for t, nxt in items[page * PAGE:(page + 1) * PAGE]:
        lab = f"▶️ {t['name'][:28]} → S{nxt['season']:02d}E{nxt['episode']:02d}"
        ud["map"][lab] = ("next", t["id"])
        btns.append([lab])
    await reply(update, f"▶️ Continue watching — tap to get the next episode (it is marked watched)\nPage {page + 1}/{pages}",
                btns + nav_rows(page, pages) + [[BTN_BACK, BTN_HOME]])


def extra_rows(uid, tid):
    t = title_by_id(tid)
    fav = q("SELECT 1 FROM favs WHERE user_id=? AND title_id=?", (uid, tid))
    rows = [[BTN_UNFAV if fav else BTN_FAV]]
    if is_admin(uid) and t:
        rows.append([BTN_UNLOCK if t["pw_hash"] else BTN_LOCK, BTN_RENAME, BTN_DELTITLE])
        rows.append([BTN_META, BTN_TO_NORMAL if t.get("cartoon") else BTN_TO_CARTOON])
    return rows


def bottom_rows(kind):
    return [[BTN_RAND_S if kind == "series" else BTN_RAND_M], [BTN_BACK, BTN_HOME]]


@view("title")
async def render_title(update, ctx, tid):
    uid, ud = update.effective_user.id, ctx.user_data
    t = title_by_id(tid)
    if not t:
        return await reply(update, "Not found.", [[BTN_HOME]])
    ud["cur_title"] = tid
    seasons = q("SELECT season, COUNT(DISTINCT episode) eps FROM files WHERE title_id=? AND deleted=0 "
                "GROUP BY season ORDER BY season", (tid,))
    wrows = {r["season"]: r["w"] for r in q(
        "SELECT f.season, COUNT(DISTINCT f.episode) w FROM files f JOIN watched w ON w.num=f.num AND w.user_id=? "
        "WHERE f.title_id=? AND f.deleted=0 GROUP BY f.season", (uid, tid))}
    ud["map"], btns = {}, []
    for s in seasons:
        name = "Specials" if s["season"] == 0 else f"Season {s['season']}"
        lab = f"{name} · {wrows.get(s['season'], 0)}/{s['eps']}"
        ud["map"][lab] = ("season", tid, s["season"])
        btns.append(lab)
    total_w = sum(wrows.values())
    text = (f"{'🔒 ' if t['pw_hash'] else ''}📺 {t['name']}\n"
            f"{ref(t)} · {len(seasons)} seasons · {t['eps']} episodes · watched {total_w}/{t['eps']}")
    await reply_card(update, ctx, t, text, chunk(btns, 2) + extra_rows(uid, tid) + bottom_rows("series"))


@view("season")
async def render_season(update, ctx, tid, season, page):
    uid, ud = update.effective_user.id, ctx.user_data
    t = title_by_id(tid)
    if not t:
        return await reply(update, "Not found.", [[BTN_HOME]])
    ud["cur_title"] = tid
    files = q("SELECT * FROM files WHERE title_id=? AND season=? AND deleted=0 ORDER BY episode, num", (tid, season))
    wset = {r["num"] for r in q("SELECT w.num FROM watched w JOIN files f ON f.num=w.num "
                                "WHERE w.user_id=? AND f.title_id=?", (uid, tid))}
    eps = OrderedDict()
    for f in files:
        eps.setdefault(f["episode"], []).append(f)
    keys = list(eps)
    pages = max(1, math.ceil(len(keys) / EP_PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], btns = {}, []
    for e in keys[page * EP_PAGE:(page + 1) * EP_PAGE]:
        g = eps[e]
        tick = "✅ " if any(f["num"] in wset for f in g) else ""
        lab = f"{tick}{'Pack' if e == 0 else f'E{e:02d}'}" + (f" ×{len(g)}" if len(g) > 1 else "")
        ud["map"][lab] = ("file", g[0]["num"]) if len(g) == 1 else ("files", tid, season, e)
        btns.append(lab)
    name = "Specials" if season == 0 else f"Season {season}"
    done = sum(1 for e in keys if any(f["num"] in wset for f in eps[e]))
    text = f"📺 {t['name']} — {name}\n{ref(t)} · {len(keys)} episodes · watched {done}/{len(keys)} · page {page + 1}/{pages}"
    rows = (chunk(btns, 3) + nav_rows(page, pages) + [[BTN_SEND_SEASON], [BTN_MARK_SEASON, BTN_UNMARK_SEASON]]
            + extra_rows(uid, tid) + bottom_rows("series"))
    await reply_card(update, ctx, t, text, rows)


@view("files")
async def render_files(update, ctx, tid, season, episode, page=0):
    uid, ud = update.effective_user.id, ctx.user_data
    t = title_by_id(tid)
    if not t:
        return await reply(update, "Not found.", [[BTN_HOME]])
    ud["cur_title"] = tid
    sql, args = FILE_Q + "WHERE f.title_id=? AND f.deleted=0", [tid]
    if season is not None:
        sql, args = sql + " AND f.season=?", args + [season]
    if episode is not None:
        sql, args = sql + " AND f.episode=?", args + [episode]
    allf = q(sql + (" ORDER BY f.num" if t["kind"] == "collection" else " ORDER BY f.size DESC"), args)
    pages = max(1, math.ceil(len(allf) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], rows = {}, []
    for f in allf[page * PAGE:(page + 1) * PAGE]:
        lab = variant_label(f)
        ud["map"][lab] = ("file", f["num"])
        rows.append([lab])
    lock = "🔒 " if t["pw_hash"] else ""
    if t["kind"] == "series":
        head = f"📺 {t['name']} · S{season:02d}E{episode:02d}"
    elif t["kind"] == "collection":
        head = f"{lock}🗂 {t['name']} · {len(allf)} movies · {ref(t)}"
    else:
        head = f"{lock}🎬 {t['name']}" + (f" ({t['year']})" if t["year"] else "") + f" · {ref(t)}"
    await reply_card(update, ctx, t, f"{head}\n{len(allf)} file(s) — tap one to receive it. Page {page + 1}/{pages}",
                     rows + nav_rows(page, pages) + extra_rows(uid, tid) + bottom_rows(t["kind"]))


# ===================================================================== opening titles / search
async def open_title(update, ctx, t):
    uid, ud = update.effective_user.id, ctx.user_data
    if not t or (t.get("nsfw") and not nsfw_on(uid)):
        return await reply(update, "Not found.")
    if locked_for(uid, t):
        ud["state"], ud["pw_title"] = "password", t["id"]
        return await reply(update, f"🔒 “{t['name']}” is password protected.\nSend the password:", [[BTN_HOME]])
    if t["kind"] in ("movie", "collection"):
        return await go(update, ctx, ("files", t["id"], None, None, 0))
    seasons = q("SELECT DISTINCT season FROM files WHERE title_id=? AND deleted=0", (t["id"],))
    if len(seasons) == 1:
        await go(update, ctx, ("season", t["id"], seasons[0]["season"], 0))
    else:
        await go(update, ctx, ("title", t["id"]))


async def do_search(update, ctx, text):
    ud, uid = ctx.user_data, update.effective_user.id
    kind, qs = None, text.strip()
    if qs[:2].lower() in ("s:", "m:"):
        kind, qs = ("series" if qs[0].lower() == "s" else "movie"), qs[2:].strip()
    m = re.match(r"^#\s*(\d+(?:\s*[-,]\s*\d+)*)$", qs)               # "#45301" or "#45301-45305"
    if m:
        return await manual(update, ctx, [m.group(1).replace(" ", "")])
    if FREF_RE.match(qs):                                             # F#3 = franchise number 3
        f = franchise_by_ref(qs)
        return await go(update, ctx, ("franchise", f["id"], 0)) if f else await reply(update, f"❌ Nothing is numbered {qs}.")
    if re.match(r"^(?:[*+]\s*\d+|[tT]\s*#\s*\d+)$", qs):                  # *250 series, +12 collection, T#57 any title
        t = title_by_ref(qs)
        return await open_title(update, ctx, t) if t else await reply(update, f"❌ Nothing is numbered {qs}.")
    if qs.isdigit():                                                  # bare digits: a movie called "1917"? else file #
        hit = search_titles(qs, kind)
        if not (hit and hit[0]["nk"] == norm(qs)) and get_file(int(qs)):
            return await deliver(update, ctx, int(qs))
    name_part, s, e = parse_episode_query(qs)
    res = search_titles(name_part or qs, "series" if s is not None else kind)
    fres = search_franchises(qs, kind, uid) if s is None else []
    if not res and not fres:
        return await reply(update, f"😕 Nothing found for “{qs}”.\nTip: try just the main words. "
                                   f"Prefix with s: or m: to search only series or movies.")
    if s is not None:
        t = res[0]
        if locked_for(uid, t):
            return await open_title(update, ctx, t)
        if e is not None:
            n = q("SELECT COUNT(*) c FROM files WHERE title_id=? AND season=? AND episode=? AND deleted=0",
                  (t["id"], s, e))[0]["c"]
            if n == 1:
                f = q("SELECT num FROM files WHERE title_id=? AND season=? AND episode=? AND deleted=0",
                      (t["id"], s, e))[0]
                ud["cur_title"] = t["id"]
                return await deliver(update, ctx, f["num"])
            if n > 1:
                return await go(update, ctx, ("files", t["id"], s, e, 0))
        elif q("SELECT 1 FROM files WHERE title_id=? AND season=? AND deleted=0", (t["id"], s)):
            return await go(update, ctx, ("season", t["id"], s, 0))
        res = search_titles(name_part or qs, kind)
    if len(res) + len(fres) == 1:
        return await go(update, ctx, ("franchise", fres[0]["_f"]["id"], 0)) if fres else await open_title(update, ctx, res[0])
    await go(update, ctx, ("results", qs, kind, 0))


async def manual(update, ctx, args):
    uid = update.effective_user.id
    nums = parse_nums(args)
    if not nums:
        return await reply(update, "Send a file number like 123 or a range like 120-125.")
    if len(nums) > MAX_MANUAL and not is_admin(uid):
        nums = nums[:MAX_MANUAL]
    for n in nums:
        await deliver(update, ctx, n)
        if len(nums) > 1:
            await asyncio.sleep(0.5)


# ===================================================================== random
def pick_random(uid, kind):
    pool = [t for t in sfw(all_titles(), uid) if t["kind"] == kind and not t["pw_hash"]]
    if not pool:
        return None
    started = {r["tid"] for r in q("SELECT DISTINCT f.title_id tid FROM watched w JOIN files f ON f.num=w.num "
                                   "WHERE w.user_id=?", (uid,))}
    fresh = [t for t in pool if t["id"] not in started]
    return random.choice(fresh or pool)


# ===================================================================== stats
def stats_text(uid):
    L = []
    nf = "" if nsfw_on(uid) else " AND t.nsfw=0"
    lib = q("SELECT COUNT(*) files, COALESCE(SUM(f.size),0) bytes FROM files f JOIN titles t ON t.id=f.title_id WHERE f.deleted=0" + nf)[0]
    ser = q("SELECT COUNT(DISTINCT t.id) c FROM titles t JOIN files f ON f.title_id=t.id AND f.deleted=0 "
            "WHERE t.kind='series'" + nf)[0]["c"]
    eps = q("SELECT COUNT(*) c FROM (SELECT DISTINCT f.title_id,f.season,f.episode FROM files f JOIN titles t "
            "ON t.id=f.title_id WHERE t.kind='series' AND f.deleted=0" + nf + ")")[0]["c"]
    mov = q("SELECT COUNT(DISTINCT t.id) c FROM titles t JOIN files f ON f.title_id=t.id AND f.deleted=0 "
            "WHERE t.kind='movie'" + nf)[0]["c"]
    col = q("SELECT COUNT(DISTINCT t.id) c FROM titles t JOIN files f ON f.title_id=t.id AND f.deleted=0 "
            "WHERE t.kind='collection'" + nf)[0]["c"]
    L += ["📊 LIBRARY",
          f"📺 Series: {ser}  ·  episodes: {eps}",
          f"🎬 Movies: {mov}  ·  🗂 Collections: {col}",
          f"📁 Files: {lib['files']}  ·  {fmt_size(lib['bytes'])}"]
    ch = q("SELECT chat_id, COUNT(*) c, COALESCE(SUM(size),0) b FROM files WHERE deleted=0 GROUP BY chat_id ORDER BY c DESC")
    if ch:
        L.append("\n📡 Channels")
        for r in ch:
            L.append(f"  • {CHANNELS.get(r['chat_id'], r['chat_id'])}: {r['c']} files ({fmt_size(r['b'])})")
    ql = q("SELECT COALESCE(quality,'unknown') ql, COUNT(*) c FROM files WHERE deleted=0 GROUP BY ql ORDER BY c DESC LIMIT 6")
    L.append("\n🎞 Quality: " + " · ".join(f"{r['ql']} {r['c']}" for r in ql))
    lg = q("SELECT lang, COUNT(*) c FROM files WHERE deleted=0 AND lang IS NOT NULL GROUP BY lang ORDER BY c DESC LIMIT 6")
    if lg:
        L.append("🗣 Languages: " + " · ".join(f"{r['lang']} {r['c']}" for r in lg))
    top = sorted((t for t in all_titles() if t["kind"] == "series"), key=lambda t: -t["eps"])[:5]
    if top:
        L.append("\n🏆 Biggest series")
        L += [f"  • {t['name']} — {t['eps']} eps" for t in top]
    w = q("SELECT COUNT(*) c FROM watched WHERE user_id=?", (uid,))[0]["c"]
    fv = q("SELECT COUNT(*) c FROM favs WHERE user_id=?", (uid,))[0]["c"]
    rc = q("SELECT COUNT(*) c FROM sent WHERE user_id=?", (uid,))[0]["c"]
    L += ["\n👤 YOU", f"✅ Watched: {w}  ·  ⭐ Favorites: {fv}  ·  📥 Received: {rc}"]
    if is_admin(uid):
        now = int(time.time())
        u = q("SELECT COUNT(*) total, SUM(last_seen>?) d1, SUM(last_seen>?) d7, SUM(banned) b, SUM(blocked) bl FROM users",
              (now - 86400, now - 7 * 86400))[0]
        s_all = q("SELECT COUNT(*) c FROM sent")[0]["c"]
        s_day = q("SELECT COUNT(*) c FROM sent WHERE ts>?", (now - 86400,))[0]["c"]
        L += ["\n🛠 ADMIN",
              f"👥 Users: {u['total']} · active 24h: {u['d1'] or 0} · 7d: {u['d7'] or 0} · banned: {u['b'] or 0} · blocked bot: {u['bl'] or 0}",
              f"📤 Deliveries: {s_all} total · {s_day} in 24h"]
        pop = q("SELECT t.name, SUM(f.downloads) d FROM files f JOIN titles t ON t.id=f.title_id "
                "GROUP BY t.id HAVING d>0 ORDER BY d DESC LIMIT 5")
        if pop:
            L.append("🔥 Most requested: " + " · ".join(f"{r['name']} ({r['d']})" for r in pop))
        locked = q("SELECT COUNT(*) c FROM titles WHERE pw_hash IS NOT NULL")[0]["c"]
        dele = q("SELECT COUNT(*) c FROM files WHERE deleted=1")[0]["c"]
        miss = q("SELECT COUNT(*) c FROM files WHERE missing=1 AND deleted=0")[0]["c"]
        L.append(f"🔒 Locked series: {locked} · 🗑 Deleted: {dele} · ⚠️ Broken: {miss}")
    return "\n".join(L)


# ===================================================================== dedupe
def compute_dups():
    base = "FROM files f JOIN titles t ON t.id=f.title_id WHERE f.deleted=0 AND t.kind!='collection' "
    cols = ("SELECT MAX(t.name) name, MAX(f.season) s, MAX(f.episode) e, MAX(f.quality) ql, "
            "GROUP_CONCAT(f.num||':'||COALESCE(f.size,0)||':'||COALESCE(f.quality,'')) g ")

    def members(cell):
        out = []
        for part in cell.split(","):
            n, s, ql = part.split(":", 2)
            out.append((int(n), int(s), ql or None))
        return out

    rm_strict, rm_best, lines = [], [], []
    for r in q(cols + base + "GROUP BY f.title_id, f.season, f.episode, f.quality, f.lang HAVING COUNT(*)>1"):
        g = sorted(members(r["g"]), key=lambda m: (m[1], -m[0]), reverse=True)
        rm_strict += [m[0] for m in g[1:]]
        lines.append(f"{r['name']} S{r['s'] or 0}E{r['e'] or 0} {r['ql']}: keep #{g[0][0]}, drop " +
                     ", ".join(f"#{m[0]}" for m in g[1:]))
    for r in q(cols + base + "GROUP BY f.title_id, f.season, f.episode HAVING COUNT(*)>1"):
        g = sorted(members(r["g"]), key=lambda m: (QUALITY_RANK.get(m[2], -1), m[1], -m[0]), reverse=True)
        rm_best += [m[0] for m in g[1:]]
    return rm_strict, rm_best, lines


# ===================================================================== broadcast
async def safe_copy(bot, to, src_chat, src_msg):
    for _ in range(2):
        try:
            await bot.copy_message(chat_id=to, from_chat_id=src_chat, message_id=src_msg)
            return "ok"
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except Forbidden:
            return "blocked"
        except TelegramError:
            return "fail"
    return "fail"


async def run_broadcast(bot, admin_id, src_chat, src_msg):
    users = q("SELECT id FROM users WHERE banned=0 AND blocked=0")
    ok = fail = blocked = 0
    for u in users:
        r = await safe_copy(bot, u["id"], src_chat, src_msg)
        if r == "ok":
            ok += 1
        elif r == "blocked":
            blocked += 1
            x("UPDATE users SET blocked=1 WHERE id=?", (u["id"],))
        else:
            fail += 1
        await asyncio.sleep(0.05)
    await bot.send_message(admin_id, f"📢 Broadcast finished\n✅ delivered: {ok}\n🚫 blocked bot: {blocked}\n❌ failed: {fail}")


# ===================================================================== actions (menu buttons)
async def a_search(update, ctx):
    ctx.user_data["state"] = "search"
    await reply(update, "🔎 Type a title (typos are fine).\n"
                        "• add s01e03 to jump straight to an episode: “dark s02e05”\n"
                        "• prefix s: or m: to search only series or movies\n"
                        "• #45301 = that exact file · *250 = series number 250 · +12 = collection 12 · T#57 = any title", [[BTN_HOME]])


async def a_rand(update, ctx, kind):
    t = pick_random(update.effective_user.id, kind)
    if not t:
        return await reply(update, "Nothing to pick from yet.")
    await open_title(update, ctx, t)


async def a_rand_s(update, ctx):
    await a_rand(update, ctx, "series")


async def a_rand_m(update, ctx):
    await a_rand(update, ctx, "movie")


async def a_series(update, ctx):
    await go(update, ctx, ("letters", "series"))


async def a_movies(update, ctx):
    await go(update, ctx, ("letters", "movie"))


async def a_cont(update, ctx):
    await go(update, ctx, ("cont", 0))


async def a_favs(update, ctx):
    await go(update, ctx, ("favs", 0))


async def a_recent(update, ctx):
    await go(update, ctx, ("recent", 0))


async def a_all_chat(update, ctx):
    v = ctx.user_data.get("view")
    if not v or v[0] != "results":
        return await reply(update, "Run a search first.")
    fr_lines = [f"F#{e['_f']['id']} · {F_ICON[e['_f']['kind']]} {e['_f']['name']} · {e['_f']['n']} items"
                for e in search_franchises(v[1], v[2], update.effective_user.id)]
    items = sfw(search_titles(v[1], v[2]), update.effective_user.id)
    icons = {"series": "📺", "movie": "🎬", "collection": "🗂"}
    lines = []
    for t in items:
        extra = f" · {t['eps']} ep" if t["kind"] == "series" else (
            f" · {t['n']} movies" if t["kind"] == "collection" else (f" ({t['year']})" if t["year"] else ""))
        lines.append(f"{ref(t)} · {icons.get(t['kind'], '🎬')}{'🔒' if t['pw_hash'] else ''} {t['name']}{extra}")
    msgs, cur = [], f"🔎 “{v[1]}” — all {len(items) + len(fr_lines)} results (type *250, +12, T#57 or F#3 to open one):\n"
    for ln in fr_lines + lines:
        if len(cur) + len(ln) + 1 > 3800:
            msgs.append(cur)
            cur = ""
        cur += ln + "\n"
    msgs.append(cur)
    for m in msgs[:60]:
        await update.effective_message.reply_text(m)
        await asyncio.sleep(0.3)


async def a_manual(update, ctx):
    ctx.user_data["state"] = "manual"
    await reply(update, "🔢 Send a file number (e.g. 1234) or a range (e.g. 1200-1210).", [[BTN_HOME]])


async def a_stats(update, ctx):
    await reply(update, stats_text(update.effective_user.id))


async def a_fav(update, ctx):
    tid, uid = ctx.user_data.get("cur_title"), update.effective_user.id
    if not tid:
        return
    if q("SELECT 1 FROM favs WHERE user_id=? AND title_id=?", (uid, tid)):
        x("DELETE FROM favs WHERE user_id=? AND title_id=?", (uid, tid))
        msg = "💔 Removed from favorites."
    else:
        x("INSERT OR IGNORE INTO favs(user_id,title_id) VALUES(?,?)", (uid, tid))
        msg = "⭐ Added to favorites."
    v = ctx.user_data.get("view")
    await reply(update, msg)
    if v:
        await go(update, ctx, v, push=False)


def season_nums(ctx):
    v = ctx.user_data.get("view")
    if not v or v[0] != "season":
        return None, []
    return v, [r["num"] for r in q("SELECT num FROM files WHERE title_id=? AND season=? AND deleted=0", (v[1], v[2]))]


async def a_mark_season(update, ctx, flag=True):
    v, nums = season_nums(ctx)
    if not nums:
        return
    mark_watched(update.effective_user.id, nums, flag)
    await go(update, ctx, v, push=False)


async def a_unmark_season(update, ctx):
    await a_mark_season(update, ctx, False)


async def a_send_season(update, ctx):
    v = ctx.user_data.get("view")
    if not v or v[0] != "season":
        return
    uid = update.effective_user.id
    files = q("SELECT * FROM files WHERE title_id=? AND season=? AND deleted=0 ORDER BY episode, num", (v[1], v[2]))
    eps = OrderedDict()
    for f in files:
        eps.setdefault(f["episode"], []).append(f)
    await reply(update, f"📦 Sending {len(eps)} episodes… (send /stop to cancel)")
    ctx.user_data["stop"] = False
    for g in eps.values():
        if ctx.user_data.get("stop"):
            await reply(update, "⏹ Stopped.")
            return
        f = get_file(best_variant(g)["num"])
        ok, err = await send_file(ctx, uid, f)
        if not ok:
            return await reply(update, err)
        await asyncio.sleep(0.7)


async def a_lock(update, ctx):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if t:
        await start_lock(update, ctx, t)


async def a_unlock(update, ctx):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if t:
        await do_unlock(update, ctx, t)


async def a_rename(update, ctx):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if not t:
        return await reply(update, "Open a title first.")
    ctx.user_data["state"], ctx.user_data["rn_title"] = "rename", t["id"]
    await reply(update, f"✏️ Send the new name for “{t['name']}”:", [[BTN_HOME]])


async def a_deltitle(update, ctx):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if not t:
        return
    nums = [r["num"] for r in q("SELECT num FROM files WHERE title_id=? AND deleted=0", (t["id"],))]
    await ask_delete(update, ctx, nums, f"“{t['name']}”")


async def ask_delete(update, ctx, nums, what):
    if not nums:
        return await reply(update, "Nothing to delete.")
    ctx.user_data["pending"] = ("delete", nums)
    await reply(update, f"🗑 Hide {len(nums)} file(s) of {what} from the bot?\n"
                        f"(Nothing is removed from your channels. Undo with /restore.)", [[BTN_CONFIRM, BTN_CANCEL]])


async def a_confirm(update, ctx):
    p = ctx.user_data.pop("pending", None)
    if not p:
        return
    if p[0] == "delete":
        set_deleted(p[1], 1)
        await reply(update, f"🗑 Hidden {len(p[1])} file(s).")
        await home(update, ctx)
    elif p[0] == "fdelete":
        x("DELETE FROM fitems WHERE fid=?", (p[1],))
        x("DELETE FROM franchises WHERE id=?", (p[1],))
        await reply(update, "🗑 Franchise deleted.")
        await home(update, ctx)


async def a_cancel(update, ctx):
    for k in ("pending", "bc", "dd"):
        ctx.user_data.pop(k, None)
    await reply(update, "Cancelled.")
    await home(update, ctx)


async def a_admin(update, ctx):
    await reply(update,
                "🛠 Admin panel\n\n"
                "/delete <n | a-b | series | season>   hide files\n"
                "/restore <n | a-b | all>   un-hide\n"
                "/rename [old =>] new name\n"
                "/lockseries [name] [| password]\n"
                "/unlockseries [name]\n"
                "/dedupe   /broadcast   /reload\n"
                "/ban <id>  /unban <id>  /users  /broken\n"
                "/export  Excel file of every title and franchise\n\n"
                "GROUPING (file numbers = the #numbers; refs: *250 series, +12 collection, T#57 any title)\n"
                "/series 100-140 Name [season=2]   files -> a series\n"
                "/collection 15770-15964 Name   different films -> one collection\n"
                "/movie 500-501 Name (2010)   several qualities of ONE movie\n"
                "/addto *250 300-310 [season=2]   add files to a title\n"
                "/merge *250 *251 +4   move whole titles into the first one\n"
                "/ungroup 100-140   undo hand-grouping of those files\n"
                "/info *250   details of a title\n"
                "/needsnaming   /unnamed   lists to work through\n\n"
                "NSFW  /nsfw *250 on|off (or +12, T#57, file numbers)  /nsfwscan [apply]  /nsfwpass <password|off>  /nsfwlist\n"
                "TMDB  /tmdbstatus  /tmdbsync [*250]  /tmdbfix *250 tv|movie <tmdb id>\n"
                "POSTER/INFO BY HAND  🖼 button on a title, or /setposter *250 (then send a photo)  /setinfo *250 | rating 7.8 | year 1966 | genres A, B | plot …\n"
                "AUTO-DELETE  /autodelete 24 | off\n\n"
                "CARTOONS & FRANCHISES\n"
                "/franchise new cartoon|movie Name   then   /fadd F#3 season *250 season=1 | movie T#57 T#58 | series *251 | extra 5000-5010 Label\n"
                "/fshow F#3   /fmove F#3 4 1   /fremove F#3 4   /frename F#3 Name   /fkind F#3 cartoon|movie   /fdelete F#3 confirm\n"
                "/cartoon *250 on|off   move a series (or movie) into / out of the Cartoons section\n"
                "/setposter *250 1399  or  F#3 collection 1241   a TMDB id fills poster + plot + genres\n"
                "/fixnumbers  tidy the numbers of files saved inside the bot (preview first)\n"
                "SAVING NEW FILES\n"
                "Forward or send videos/files to this chat: they are saved, numbered (from #100001) and grouped "
                "automatically. Files forwarded from a channel that are already in the library are recognised.\n"
                "/target *250 [season=2] | series Name | collection Name | off   send the next files to one title\n"
                "/namelast movie Name (2010) | series Name season=1   name the files you just sent\n"
                "New posts in your channels are saved automatically (the bot must be a channel admin).",
                [[BTN_NEEDS, BTN_UNNAMED], [BTN_BROADCAST, BTN_DEDUPE], [BTN_USERS, BTN_RELOAD], [BTN_HOME]])


async def a_needsnaming(update, ctx):
    await show_needsnaming(update, ctx)


async def a_unnamed(update, ctx):
    await show_unnamed(update, ctx)


async def a_broadcast(update, ctx):
    ctx.user_data["state"] = "bc_wait"
    await reply(update, "📢 Send the message to broadcast (text, photo, video, file…).\nIt will be copied to every user.",
                [[BTN_HOME]])


async def a_send_bc(update, ctx):
    bc = ctx.user_data.pop("bc", None)
    if not bc:
        return
    await reply(update, "📢 Broadcasting in the background — I'll report when done.", main_rows(update.effective_user.id))
    ctx.application.create_task(run_broadcast(ctx.bot, update.effective_user.id, bc[0], bc[1]))


async def a_users(update, ctx):
    rows = q("SELECT * FROM users ORDER BY last_seen DESC LIMIT 25")
    tot = q("SELECT COUNT(*) c FROM users")[0]["c"]
    lines = [f"👥 {tot} users — latest 25:"]
    for r in rows:
        when = time.strftime("%d %b %H:%M", time.localtime(r["last_seen"]))
        flag = " 🚫" if r["banned"] else ""
        lines.append(f"{r['id']} · {r['name']} {('@' + r['username']) if r['username'] else ''} · {when}{flag}")
    await reply(update, "\n".join(lines))


async def a_reload(update, ctx):
    try:
        sync_data(force=True)
    except Exception as e:                      # noqa
        return await reply(update, f"❌ Reload failed: {e}")
    try:
        n = sync_tmdb_meta(force=True)
    except Exception as e:                      # noqa
        n = f"failed ({e})"
    await reply(update, f"🔄 data.py re-imported: {len(all_titles())} titles.\n🎞 TMDB info: {n} titles loaded from tmdb_meta.jsonl.")


async def a_dedupe(update, ctx):
    rm_s, rm_b, lines = compute_dups()
    ctx.user_data["dd"] = {"strict": rm_s, "best": rm_b, "lines": lines}
    if not rm_s and not rm_b:
        return await reply(update, "✅ No duplicates found.")
    await reply(update,
                f"🧹 Duplicate scan\n\n"
                f"• Exact duplicates (same title/episode/quality/language): {len(rm_s)} extra files\n"
                f"• Multiple qualities of the same episode/movie: {len(rm_b)} files would go if you keep only the best\n\n"
                "Removed files are only hidden (undo with /restore <numbers>).",
                [[BTN_DD_STRICT], [BTN_DD_BEST], [BTN_DD_LIST], [BTN_HOME]])


async def a_dd(update, ctx, mode):
    dd = ctx.user_data.get("dd")
    if not dd:
        return await reply(update, "Run 🧹 Dedupe first.")
    nums = dd[mode]
    if not nums:
        return await reply(update, "Nothing to remove for this option.")
    set_deleted(nums, 1)
    ctx.user_data.pop("dd", None)
    await reply(update, f"🧹 Hidden {len(nums)} duplicate file(s).")
    await home(update, ctx)


async def a_dd_strict(update, ctx):
    await a_dd(update, ctx, "strict")


async def a_dd_best(update, ctx):
    await a_dd(update, ctx, "best")


async def a_dd_list(update, ctx):
    dd = ctx.user_data.get("dd")
    if not dd or not dd["lines"]:
        return await reply(update, "No exact-duplicate list available.")
    buf = io.BytesIO("\n".join(dd["lines"]).encode())
    buf.name = "duplicates.txt"
    await update.effective_message.reply_document(buf)


def set_nsfw(uid, on):
    x("UPDATE users SET nsfw=?, nsfw_since=? WHERE id=?", (1 if on else 0, int(time.time()), uid))
    _nsfw_cache.pop(uid, None)


async def a_cartoons(update, ctx):
    await go(update, ctx, ("fletters", "cartoon"))


async def a_filmo(update, ctx):
    await go(update, ctx, ("filmo_letters",))


async def a_filmo_search(update, ctx):
    ctx.user_data["state"] = "filmo"
    await reply(update, "🎭 Send an actor or actress name to see their films and shows in the library.\n"
                        "Or press Home.", [[BTN_HOME]])


async def a_franchises(update, ctx):
    await go(update, ctx, ("fletters", "movie"))


async def a_set_cartoon(update, ctx, flag):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if not t:
        return await reply(update, "Open a title first.")
    x("UPDATE titles SET cartoon=? WHERE id=?", (1 if flag else 0, t["id"]))
    invalidate()
    await reply(update, f"🎨 “{t['name']}” moved to Cartoons." if flag else f"📺 “{t['name']}” moved back to the normal lists.")
    v = ctx.user_data.get("view")
    if v:
        await go(update, ctx, v, push=False)


async def a_to_cartoon(update, ctx):
    await a_set_cartoon(update, ctx, True)


async def a_to_normal(update, ctx):
    await a_set_cartoon(update, ctx, False)


async def a_f_add(update, ctx):
    f = q("SELECT * FROM franchises WHERE id=?", (ctx.user_data.get("cur_franchise"),))
    if not f:
        return await reply(update, "Open a franchise first.")
    r = f[0]
    await reply(update, f"➕ Adding to “{r['name']}” (F#{r['id']}):\n"
                        f"/fadd F#{r['id']} movie T#57 T#58 T#59   movies, in this order\n"
                        f"/fadd F#{r['id']} season *250 season=1   one season of a series\n"
                        f"/fadd F#{r['id']} series *251   a whole TV series\n"
                        f"/fadd F#{r['id']} extra 5000-5010 Deleted scenes   loose files\n"
                        f"/fshow F#{r['id']}  /fmove  /fremove  to tidy up")


async def a_f_season(update, ctx):
    ctx.user_data["state"] = "fseason"
    await reply(update, "Send the series name or *ref, then the season number, e.g.\n*250 2", [[BTN_HOME]])


async def a_f_coll(update, ctx):
    ctx.user_data["state"] = "fcoll"
    await reply(update, "Send the collection as +N (e.g. +12) to add all its films to this franchise.", [[BTN_HOME]])


async def a_f_rename(update, ctx):
    ctx.user_data["state"] = "frename"
    await reply(update, "✏️ Send the new name for this franchise:", [[BTN_HOME]])


async def a_f_del(update, ctx):
    f = q("SELECT * FROM franchises WHERE id=?", (ctx.user_data.get("cur_franchise"),))
    if f:
        ctx.user_data["pending"] = ("fdelete", f[0]["id"])
        await reply(update, f"🗑 Delete the franchise “{f[0]['name']}”? (Only the grouping goes; your files and titles stay.)",
                    [[BTN_CONFIRM, BTN_CANCEL]])


async def a_f_poster(update, ctx):
    fid = ctx.user_data.get("cur_franchise")
    if not fid:
        return await reply(update, "Open a franchise first.")
    ctx.user_data["state"], ctx.user_data["poster_for"], ctx.user_data["poster_for_f"] = "poster_wait", None, fid
    await reply(update, "🖼 Send the poster (photo or image link), or a TMDB id such as: collection 1241 / tv 1399 / movie 603. Home to cancel.", [[BTN_HOME]])


async def a_meta(update, ctx):
    t = title_by_id(ctx.user_data.get("cur_title"))
    if not t:
        return await reply(update, "Open a title first.")
    ctx.user_data["state"], ctx.user_data["poster_for"], ctx.user_data["poster_for_f"] = "poster_wait", t["id"], None
    await reply(update, f"🖼 Poster for “{t['name']}”: send it now as a photo, an image link, or a TMDB id (e.g. 1399, tv 1399, movie 603).\n\n"
                        f"Other details: /setinfo {ref(t)} | rating 7.8 | year 1966 | genres Comedy, Romance | plot Short text\n"
                        "Press Home to cancel.", [[BTN_HOME]])


async def a_browse(update, ctx):
    await go(update, ctx, ("browse",))


async def a_nsfw(update, ctx):
    uid = update.effective_user.id
    if nsfw_on(uid):
        set_nsfw(uid, False)
        return await reply(update, "🔞 NSFW hidden again.", main_rows(uid))
    if is_admin(uid):
        set_nsfw(uid, True)
        return await reply(update, "🔞 NSFW visible (admin).", main_rows(uid))
    if not q("SELECT val FROM meta WHERE key='nsfw_pw'"):
        return await reply(update, "🔞 NSFW content is not available on this bot.")
    ctx.user_data["state"] = "nsfw_pw"
    await reply(update, "🔞 Adults only (18+). By continuing you confirm you are an adult.\n"
                        "Send the NSFW password (I delete your message right away). Press Home to cancel.", [[BTN_HOME]])


ACTIONS = {
    BTN_SEARCH: a_search, BTN_RAND_S: a_rand_s, BTN_RAND_M: a_rand_m, BTN_SERIES: a_series,
    BTN_MOVIES: a_movies, BTN_CONT: a_cont, BTN_FAVS: a_favs, BTN_RECENT: a_recent,
    BTN_CARTOONS: a_cartoons, BTN_FRANCHISES: a_franchises, BTN_FILMO: a_filmo,
    BTN_FILMO_SEARCH: a_filmo_search, BTN_TO_CARTOON: a_to_cartoon, BTN_TO_NORMAL: a_to_normal,
    BTN_F_ADD: a_f_add, BTN_F_SEASON: a_f_season, BTN_F_COLL: a_f_coll,
    BTN_F_RENAME: a_f_rename, BTN_F_DEL: a_f_del, BTN_F_POSTER: a_f_poster,
    BTN_META: a_meta, BTN_BROWSE: a_browse, BTN_NSFW_ON: a_nsfw, BTN_NSFW_OFF: a_nsfw, BTN_MANUAL: a_manual, BTN_STATS: a_stats, BTN_ALL_CHAT: a_all_chat, BTN_NEEDS: a_needsnaming, BTN_UNNAMED: a_unnamed, BTN_FAV: a_fav, BTN_UNFAV: a_fav,
    BTN_MARK_SEASON: a_mark_season, BTN_UNMARK_SEASON: a_unmark_season, BTN_SEND_SEASON: a_send_season,
    BTN_LOCK: a_lock, BTN_UNLOCK: a_unlock, BTN_RENAME: a_rename, BTN_DELTITLE: a_deltitle,
    BTN_CONFIRM: a_confirm, BTN_CANCEL: a_cancel, BTN_ADMIN: a_admin, BTN_BROADCAST: a_broadcast,
    BTN_SEND_BC: a_send_bc, BTN_USERS: a_users, BTN_RELOAD: a_reload, BTN_DEDUPE: a_dedupe,
    BTN_DD_STRICT: a_dd_strict, BTN_DD_BEST: a_dd_best, BTN_DD_LIST: a_dd_list,
}


# ===================================================================== lock / rename flows
async def start_lock(update, ctx, t, pw=None):
    if pw:
        return await set_lock(update, ctx, t, pw)
    ctx.user_data["state"], ctx.user_data["pw_title"] = "set_pw", t["id"]
    await reply(update, f"🔒 Send a password for “{t['name']}” (min 4 characters).\n"
                        f"I'll delete your message right after.", [[BTN_HOME]])


async def set_lock(update, ctx, t, pw):
    if len(pw) < 4:
        return await reply(update, "Password too short (min 4).")
    x("UPDATE titles SET pw_hash=? WHERE id=?", (hash_pw(pw), t["id"]))
    x("DELETE FROM unlocks WHERE title_id=?", (t["id"],))
    invalidate()
    try:
        await update.effective_message.delete()
    except TelegramError:
        pass
    ctx.user_data["state"] = None
    await update.effective_chat.send_message(f"🔒 “{t['name']}” is now locked. Users must enter the password.",
                                             reply_markup=kb(main_rows(update.effective_user.id)))


async def do_unlock(update, ctx, t):
    x("UPDATE titles SET pw_hash=NULL WHERE id=?", (t["id"],))
    x("DELETE FROM unlocks WHERE title_id=?", (t["id"],))
    invalidate()
    await reply(update, f"🔓 “{t['name']}” is no longer locked.")


def resolve_title(ctx, text, kind=None):
    if not text:
        return title_by_id(ctx.user_data.get("cur_title"))
    if REF_RE.match(text.strip()):
        t = title_by_ref(text)
        if t:
            return t
    res = search_titles(text, kind)
    return res[0] if res else None


# ===================================================================== state handlers
async def handle_state(update, ctx, state, t):
    ud, uid = ctx.user_data, update.effective_user.id
    if state == "search":
        ud["state"] = None
        return await do_search(update, ctx, t)
    if state == "manual":
        ud["state"] = None
        if REF_RE.match(t.strip()):
            return await do_search(update, ctx, t.strip())
        return await manual(update, ctx, t.split())
    if state == "password":
        tid = ud.get("pw_title")
        tt = q("SELECT * FROM titles WHERE id=?", (tid,))
        if not tt or not tt[0]["pw_hash"]:
            ud["state"] = None
            return await reply(update, "No password needed.", [[BTN_HOME]])
        bad = ud.get("pw_bad", [])
        bad = [b for b in bad if b > time.time() - 300]
        if len(bad) >= 5:
            return await reply(update, "⏳ Too many wrong attempts. Try again in a few minutes.", [[BTN_HOME]])
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        if check_pw(t, tt[0]["pw_hash"]):
            x("INSERT OR IGNORE INTO unlocks(user_id,title_id) VALUES(?,?)", (uid, tid))
            ud["state"], ud["pw_bad"] = None, []
            await update.effective_chat.send_message("🔓 Unlocked.")
            return await open_title(update, ctx, title_by_id(tid))
        bad.append(time.time())
        ud["pw_bad"] = bad
        return await update.effective_chat.send_message("❌ Wrong password. Try again or press Home.")
    if state == "fseason" and is_admin(uid):
        ud["state"] = None
        parts = t.split()
        fid = ud.get("cur_franchise")
        if len(parts) >= 2 and parts[-1].isdigit() and fid:
            title = title_by_ref(parts[0]) if REF_RE.match(parts[0]) else None
            if title and title["kind"] == "series":
                _add_item(fid, "season", title_id=title["id"], season=int(parts[-1]))
                return await reply(update, f"✅ {title['name']} season {parts[-1]} added. Open the franchise to see it.")
        return await reply(update, "Send it as *250 2 (series reference, then season number).")
    if state == "fcoll" and is_admin(uid):
        ud["state"] = None
        fid = ud.get("cur_franchise")
        t2 = title_by_ref(t.strip()) if REF_RE.match(t.strip()) else None
        if fid and t2 and t2["kind"] == "collection":
            _add_item(fid, "movie", title_id=t2["id"])
            return await reply(update, f"✅ Collection “{t2['name']}” added to the franchise.")
        return await reply(update, "Send a collection reference such as +12.")
    if state == "filmo":
        ud["state"] = None
        try:
            p = await get_person(t.strip())
        except (httpx.HTTPError, RuntimeError) as e:
            return await reply(update, f"TMDB said no: {e}", [[BTN_HOME]])
        if not p:
            return await reply(update, f"No person found for “{t}”.", [[BTN_HOME]])
        return await go(update, ctx, ("filmo_person", p["id"], 0))
    if state == "frename" and is_admin(uid):
        ud["state"] = None
        if ud.get("cur_franchise") and t.strip():
            x("UPDATE franchises SET name=? WHERE id=?", (t.strip()[:120], ud["cur_franchise"]))
            await reply(update, f"✏️ Renamed to “{t.strip()[:120]}”.")
            return await go(update, ctx, ud["view"], push=False) if ud.get("view") else None
        return
    if state == "poster_wait" and is_admin(uid):
        fid, tid = ud.get("poster_for_f"), ud.get("poster_for")
        if t.lower().startswith("http"):
            if fid:
                x("UPDATE franchises SET poster=? WHERE id=?", (t.split()[0], fid))
            else:
                set_meta(tid, poster=t.split()[0])
            ud["state"] = None
            return await reply(update, "🖼 Poster saved.", [[BTN_BACK, BTN_HOME]])
        tm = parse_tmdb_arg(t.split())
        target = get_franchise(fid) if fid else (title_row(tid) if tid else None)
        if tm and target:
            ud["state"] = None
            return await apply_tmdb_poster(update, ctx, "f" if fid else "t", target, tm[0], tm[1])
        return await reply(update, "Send a photo, an image link (https://…) or a TMDB id like 1399 / tv 1399 / movie 603 / collection 1241. Home to cancel.", [[BTN_HOME]])
    if state == "nsfw_pw":
        bad = [x_ for x_ in ud.get("nsfw_bad", []) if x_ > time.time() - 300]
        if len(bad) >= 5:
            return await reply(update, "⏳ Too many wrong attempts. Try again in a few minutes.", [[BTN_HOME]])
        try:
            await update.effective_message.delete()
        except TelegramError:
            pass
        stored = q("SELECT val FROM meta WHERE key='nsfw_pw'")
        if stored and check_pw(t, stored[0]["val"]):
            set_nsfw(uid, True)
            ud.pop("nsfw_bad", None)
            ud["state"] = None
            note = f" It switches itself off after {NSFW_HOURS:g} h." if NSFW_HOURS else ""
            return await update.effective_chat.send_message("🔞 NSFW visible." + note, reply_markup=kb(main_rows(uid)))
        bad.append(time.time())
        ud["nsfw_bad"] = bad
        return await update.effective_chat.send_message("❌ Wrong password. Try again or press Home.")
    if state == "set_pw" and is_admin(uid):
        tt = title_by_id(ud.get("pw_title"))
        return await set_lock(update, ctx, tt, t) if tt else None
    if state == "rename" and is_admin(uid):
        tid = ud.get("rn_title")
        ud["state"] = None
        return await do_rename(update, ctx, tid, t)
    if state == "bc_confirm":
        return await reply(update, "Use the buttons below.", [[BTN_SEND_BC, BTN_CANCEL]])


async def do_rename(update, ctx, tid, new):
    new = new.strip()
    if not new or not tid:
        return await reply(update, "Name can't be empty.")
    x("UPDATE titles SET name=?, renamed=1 WHERE id=?", (new[:120], tid))
    invalidate()
    await reply(update, f"✏️ Renamed to “{new[:120]}”.")
    v = ctx.user_data.get("view")
    if v and v[0] in RENDER:
        await go(update, ctx, v, push=False)


# ===================================================================== message routers
async def dispatch(update, ctx, a):
    k = a[0]
    if k == "title":
        await open_title(update, ctx, title_by_id(a[1]))
    elif k == "letter":
        await go(update, ctx, ("list", a[1], a[2], 0))
    elif k == "season":
        await go(update, ctx, ("season", a[1], a[2], 0))
    elif k == "files":
        await go(update, ctx, ("files", a[1], a[2], a[3], 0))
    elif k == "fletter":
        await go(update, ctx, ("flist", a[1], a[2], 0))
    elif k == "filmo_letter":
        await go(update, ctx, ("filmo_letter", a[1], 0))
    elif k == "filmo_person":
        await go(update, ctx, ("filmo_person", a[1], 0))
    elif k == "franchise":
        await go(update, ctx, ("franchise", a[1], 0))
    elif k == "fitem":
        it = q("SELECT * FROM fitems WHERE id=?", (a[1],))
        if not it:
            return await reply(update, "Not found.")
        it, uid = it[0], update.effective_user.id
        if it["title_id"]:
            t = title_by_id(it["title_id"])
            if t and it["season"] is not None and t["kind"] == "series" and not locked_for(uid, t) \
                    and (not t.get("nsfw") or nsfw_on(uid)):
                return await go(update, ctx, ("season", t["id"], it["season"], 0))
            return await open_title(update, ctx, t)
        await go(update, ctx, ("frange", it["id"], 0))
    elif k == "bkind":
        await go(update, ctx, ("genres", a[1]))
    elif k == "genre":
        await go(update, ctx, ("gres", a[1], a[2], "rating", "", "", "", 0))
    elif k == "gnew":
        await go(update, ctx, ("gres", "all", "", "new", "", "", "", 0))
    elif k == "gset":
        ud = ctx.user_data
        v = list(ud["view"])
        v[{"sort": 3, "decade": 4, "lang": 5, "qual": 6}[a[1]]] = a[2]
        v[-1] = 0
        nv = tuple(v)
        if ud.get("stack"):
            ud["stack"][-1] = nv
        await go(update, ctx, nv, push=False)
    elif k == "file":
        await deliver(update, ctx, a[1])
    elif k == "next":
        f = next_unwatched(update.effective_user.id, a[1])
        if not f:
            return await reply(update, "🎉 You're all caught up on this series!")
        await deliver(update, ctx, f["num"], mark=True)
        await go(update, ctx, ctx.user_data["view"], push=False)


async def open_season_episode_label(update, ctx, text):
    ud = ctx.user_data
    view = ud.get("view")
    match = re.fullmatch(r"(?:✅\s*)?E(\d{1,3})(?:\s+×\s*(\d+))?", text)
    if not view or view[0] != "season" or not match:
        return False
    _, tid, season, _page = view
    episode = int(match.group(1))
    files = q("SELECT num FROM files WHERE title_id=? AND season=? AND episode=? AND deleted=0 ORDER BY num",
              (tid, season, episode))
    if not files or (match.group(2) and len(files) != int(match.group(2))):
        return False
    ud["state"] = None
    if len(files) == 1:
        await deliver(update, ctx, files[0]["num"])
    else:
        await go(update, ctx, ("files", tid, season, episode, 0))
    return True


async def on_text(update, ctx):
    ud, uid = ctx.user_data, update.effective_user.id
    t = update.effective_message.text.strip()
    if t == BTN_HOME:
        return await home(update, ctx)
    if t == BTN_BACK:
        ud["state"] = None
        return await back(update, ctx)
    if t in ADMIN_ONLY and not is_admin(uid):
        return
    state = ud.get("state")
    if t in ACTIONS:
        ud["state"] = None
        return await ACTIONS[t](update, ctx)
    if t in (BTN_NEXT, BTN_PREV):
        ud["state"] = None
        return await paginate(update, ctx, 1 if t == BTN_NEXT else -1)
    a = ud.get("map", {}).get(t)
    if a:
        ud["state"] = None
        return await dispatch(update, ctx, a)
    if await open_season_episode_label(update, ctx, t):
        return
    if state:
        return await handle_state(update, ctx, state, t)
    await do_search(update, ctx, t)


async def on_message(update, ctx):
    ud, uid, msg = ctx.user_data, update.effective_user.id, update.effective_message
    if ud.get("state") == "bc_wait" and is_admin(uid):
        if msg.text and msg.text.strip() == BTN_HOME:
            return await home(update, ctx)
        ud["bc"] = (msg.chat_id, msg.message_id)
        ud["state"] = "bc_confirm"
        n = q("SELECT COUNT(*) c FROM users WHERE banned=0 AND blocked=0")[0]["c"]
        await ctx.bot.copy_message(uid, msg.chat_id, msg.message_id)          # preview
        return await reply(update, f"👆 Preview. Send to {n} users?", [[BTN_SEND_BC, BTN_CANCEL]])
    if ud.get("state") == "poster_wait" and is_admin(uid) and getattr(msg, "photo", None):
        if ud.get("poster_for_f"):
            x("UPDATE franchises SET poster=? WHERE id=?", ("tg:" + msg.photo[-1].file_id, ud["poster_for_f"]))
        else:
            set_meta(ud.get("poster_for"), poster="tg:" + msg.photo[-1].file_id)
        ud["state"] = None
        invalidate()
        return await reply(update, "🖼 Poster saved. Open the title again to see it.", [[BTN_BACK, BTN_HOME]])
    if (getattr(msg, "video", None) or getattr(msg, "document", None)) and uid in UPLOADERS:
        return await ingest_update(update, ctx)
    if msg.text:
        await on_text(update, ctx)


async def gate(update, ctx):
    u = update.effective_user
    if not u or u.is_bot:
        return
    touch_user(u)
    if is_admin(u.id):
        return
    row = q("SELECT banned FROM users WHERE id=?", (u.id,))
    if (ALLOWED and u.id not in ALLOWED) or (row and row[0]["banned"]):
        if update.effective_message:
            await update.effective_message.reply_text("⛔ You don't have access to this bot.")
        raise ApplicationHandlerStop


# ===================================================================== commands
def args_text(ctx):
    return " ".join(ctx.args or [])


async def cmd_start(update, ctx):
    await home(update, ctx)
    await reply(update, "👋 Welcome! Use the buttons below, or just type a title to search.\n"
                        "Type /help for commands.", main_rows(update.effective_user.id))


async def cmd_help(update, ctx):
    txt = ("Just type a name to search (typos OK). Add s01e03 to jump to an episode.\n"
           "#45301 = that exact file   *250 = series number 250   +12 = collection 12   T#57 = any title.\n\n"
           "/manual <n | a-b>  get files by number\n"
           "/watched [n | a-b | last | season | series]\n"
           "/unwatched [n | a-b | season | series]\n"
           "/stop  cancel a running season send\n"
           "/stats  library statistics\n")
    if is_admin(update.effective_user.id):
        txt += "\nAdmin: open 🛠 Admin for the list."
    await reply(update, txt)


async def cmd_manual(update, ctx):
    if ctx.args:
        await manual(update, ctx, ctx.args)
    else:
        await a_manual(update, ctx)


def targets(ctx, uid, args, default_last=False):
    ud = ctx.user_data
    words = [a.lower() for a in args]
    if not words:
        if default_last:
            n = ud.get("last") or (q("SELECT last_file FROM users WHERE id=?", (uid,)) or [{}])[0].get("last_file")
            return [n] if n else []
        return []
    if words[0] == "last":
        n = ud.get("last")
        return [n] if n else []
    if words[0] == "season":
        _v, nums = season_nums(ctx)
        return nums
    if words[0] in ("series", "title", "movie"):
        tid = ud.get("cur_title")
        return [r["num"] for r in q("SELECT num FROM files WHERE title_id=? AND deleted=0", (tid,))] if tid else []
    if REF_RE.match(args[0]):                                      # /delete *250   /watched +12
        t0 = title_by_ref(args[0])
        return [r["num"] for r in q("SELECT num FROM files WHERE title_id=? AND deleted=0", (t0["id"],))] if t0 else []
    return parse_nums(args)


async def cmd_watched(update, ctx, flag=True):
    uid = update.effective_user.id
    nums = targets(ctx, uid, ctx.args or [], default_last=True)
    if not nums:
        return await reply(update, "Tell me what: /watched 123, /watched 120-125, /watched season, /watched series "
                                   "(or send it right after receiving a file).")
    mark_watched(uid, nums, flag)
    await reply(update, f"{'✅ Marked watched' if flag else '↩️ Marked unwatched'}: {len(nums)} file(s).")


async def cmd_unwatched(update, ctx):
    await cmd_watched(update, ctx, False)


async def cmd_stop(update, ctx):
    ctx.user_data["stop"] = True
    await reply(update, "⏹ Okay.")


async def cmd_stats(update, ctx):
    await a_stats(update, ctx)


def admin_only(fn):
    async def wrapper(update, ctx):
        if not is_admin(update.effective_user.id):
            return
        return await fn(update, ctx)
    return wrapper


@admin_only
async def cmd_delete(update, ctx):
    nums = targets(ctx, update.effective_user.id, ctx.args or [])
    nums = [n for n in nums if get_file(n)]
    await ask_delete(update, ctx, nums, "your selection")


@admin_only
async def cmd_restore(update, ctx):
    if (ctx.args or [""])[0].lower() == "all":
        n = x("UPDATE files SET deleted=0 WHERE deleted=1").rowcount
        invalidate()
        return await reply(update, f"♻️ Restored {n} file(s).")
    nums = parse_nums(ctx.args or [])
    if not nums:
        return await reply(update, "Usage: /restore 123 | 120-130 | all")
    set_deleted(nums, 0)
    await reply(update, f"♻️ Restored {len(nums)} number(s) (if they existed).")


@admin_only
async def cmd_rename(update, ctx):
    txt = args_text(ctx)
    if not txt:
        return await a_rename(update, ctx)
    if "=>" in txt:
        old, new = [p.strip() for p in txt.split("=>", 1)]
        t = resolve_title(ctx, old)
    elif len(ctx.args) > 1 and REF_RE.match(ctx.args[0]) and title_by_ref(ctx.args[0]):
        t, new = title_by_ref(ctx.args[0]), " ".join(ctx.args[1:])      # /rename *250 New Name
    else:
        t, new = resolve_title(ctx, ""), txt
    if not t:
        return await reply(update, "Open a title first, or use: /rename Old name => New name")
    await do_rename(update, ctx, t["id"], new)


@admin_only
async def cmd_lock(update, ctx):
    txt, pw = args_text(ctx), None
    if "|" in txt:
        txt, pw = [p.strip() for p in txt.split("|", 1)]
    t = resolve_title(ctx, txt, "series" if txt else None)
    if not t:
        return await reply(update, "Open a series first, or: /lockseries Name [| password]")
    await start_lock(update, ctx, t, pw)


@admin_only
async def cmd_unlock(update, ctx):
    t = resolve_title(ctx, args_text(ctx), "series" if ctx.args else None)
    if not t:
        return await reply(update, "Open a series first, or: /unlockseries Name")
    await do_unlock(update, ctx, t)


@admin_only
async def cmd_dedupe(update, ctx):
    await a_dedupe(update, ctx)


@admin_only
async def cmd_broadcast(update, ctx):
    await a_broadcast(update, ctx)


@admin_only
async def cmd_reload(update, ctx):
    await a_reload(update, ctx)


@admin_only
async def cmd_users(update, ctx):
    await a_users(update, ctx)


async def _set_ban(update, ctx, flag):
    nums = parse_nums(ctx.args or [])
    if not nums:
        return await reply(update, f"Usage: /{'ban' if flag else 'unban'} <user id>")
    for n in nums:
        x("UPDATE users SET banned=? WHERE id=?", (flag, n))
    await reply(update, f"{'🚫 Banned' if flag else '✅ Unbanned'}: {len(nums)} user(s).")


@admin_only
async def cmd_ban(update, ctx):
    await _set_ban(update, ctx, 1)


@admin_only
async def cmd_unban(update, ctx):
    await _set_ban(update, ctx, 0)


@admin_only
async def cmd_broken(update, ctx):
    rows = q("SELECT f.num, t.name, f.season, f.episode FROM files f JOIN titles t ON t.id=f.title_id "
             "WHERE f.missing=1 AND f.deleted=0 ORDER BY f.num LIMIT 60")
    if not rows:
        return await reply(update, "✅ No broken files recorded.")
    await reply(update, "⚠️ Files that failed to copy (message deleted or bot lost access):\n" +
                "\n".join(f"#{r['num']} {r['name']} S{r['season'] or 0}E{r['episode'] or 0}" for r in rows) +
                "\n\nHide them with /delete <numbers>.")


# ===================================================================== in-bot grouping (admin)
RANGE_RE = re.compile(r"^#?\d+(?:-#?\d+)?(?:,#?\d+(?:-#?\d+)?)*$")
REF_RE = re.compile(r"^(?:[*+]\s*\d+|[tT]\s*#?\s*\d+)$")
ICON = {"series": "📺", "movie": "🎬", "collection": "🗂"}


def ref(t):
    """the short number to type in search: *250 (series), +12 (collection), T#57 (anything)"""
    key = (t["id"], t.get("kind"), t.get("snum"))
    refs = _cache.setdefault("refs", {})
    if key in refs:
        return refs[key]
    if t.get("snum") and t["kind"] == "series":
        value = f"*{t['snum']}"
    elif t.get("snum") and t["kind"] == "collection":
        value = f"+{t['snum']}"
    else:
        value = f"T#{t['id']}"
    refs[key] = value
    return value


def title_by_ref(tok):
    tok = (tok or "").strip()
    m = re.fullmatch(r"([*+])\s*(\d+)", tok)
    if m:
        all_titles()
        return _cache["by_snum"].get(("series" if m.group(1) == "*" else "collection", int(m.group(2))))
    m = re.fullmatch(r"[tT]\s*#?\s*(\d+)", tok)
    return title_by_id(int(m.group(1))) if m else None


def new_title_id():
    """ids from 1,000,000 up never collide with the ones grouper.py hands out"""
    return max((q("SELECT MAX(id) m FROM titles")[0]["m"] or 0) + 1, 1_000_000)


def files_in(nums):
    out = []
    for i in range(0, len(nums), 500):
        out += q(f"SELECT num, orig_name, season, episode, episode_end, title_id FROM files "
                 f"WHERE deleted=0 AND num IN ({ids_in(nums[i:i + 500])})")
    return sorted(out, key=lambda r: r["num"])


def find_title(kind, name, year=None):
    key = title_key(name)
    return next((t for t in q("SELECT * FROM titles WHERE kind=?", (kind,))
                 if title_key(t["name"]) == key and (not year or not t["year"] or t["year"] == year)), None)


def get_or_create_title(kind, name, year=None, defer=False):
    t = find_title(kind, name, year)
    if t:
        return t, False
    tid = new_title_id()
    sql = ("INSERT INTO titles(id,kind,name,year,renamed,added,nsfw) VALUES(?,?,?,?,1,?,?)")
    args = (tid, kind, name.strip(), year, int(time.time()), 1 if NSFW_RE.search(name) else 0)
    if defer:
        db.execute(sql, args)
        t = q("SELECT * FROM titles WHERE id=?", (tid,))[0]
    else:
        t = x(sql, args)
        t = q("SELECT * FROM titles WHERE id=?", (tid,))[0]
    return t, True


def apply_group(kind, nums, name=None, season=None, target=None, keep=False):
    """put files into a title (creating it if needed). Returns (title row, files moved).
    Hand-grouped files are flagged ovr=1: data.py re-imports never undo them."""
    files = files_in(sorted(set(nums)))
    if not files:
        return None, 0
    if target is None:
        year = None
        if kind == "movie":
            p = parse_name(name)
            name, year = (p["title"] if p["title"] != "Unknown" else name), p["year"]
        target, _created = get_or_create_title(kind, name, year)
    kind = target["kind"]
    rows = []
    for i, f in enumerate(files, 1):
        s = e = e2 = None
        if kind == "series":
            if keep and season is None and f["season"] is not None and f["episode"] is not None:
                s, e, e2 = f["season"], f["episode"], f["episode_end"]
            else:
                p = parse_name(f["orig_name"] or "")
                has_ep = p["kind"] == "series" and p["episode"] is not None
                s = season if season is not None else (p["season"] if p["kind"] == "series" and p["season"] is not None else 1)
                e = p["episode"] if has_ep else (lead_number(f["orig_name"] or "") or i)
                e2 = p["episode_end"] if has_ep else None
        rows.append((target["id"], s, e, e2, f["num"]))
    with db:
        db.executemany("UPDATE files SET title_id=?, season=?, episode=?, episode_end=?, ovr=1 WHERE num=?", rows)
    invalidate()
    assign_numbers()
    return q("SELECT * FROM titles WHERE id=?", (target["id"],))[0], len(files)


def split_group_args(args):
    """['100-140,150', 'Boruto:', 'Next', 'season=2'] -> ('100-140,150', 'Boruto: Next', 2)"""
    if not args or not RANGE_RE.match(args[0]):
        return None
    season, name = None, []
    for a in args[1:]:
        m = re.fullmatch(r"season=(\d+)", a, re.I)
        if m:
            season = int(m.group(1))
        else:
            name.append(a)
    return args[0], " ".join(name).strip().strip("\"'"), season


async def send_chunks(update, lines, header=""):
    msgs, cur = [], header
    for ln in lines:
        if len(cur) + len(ln) + 1 > 3800:
            msgs.append(cur)
            cur = ""
        cur += ln + "\n"
    msgs.append(cur)
    for m in msgs[:40]:
        await update.effective_message.reply_text(m)
        await asyncio.sleep(0.3)


async def _group_cmd(update, ctx, kind):
    a = split_group_args(ctx.args or [])
    if not a or not a[1]:
        return await reply(update, f"Usage: /{kind} 100-140 Name" + (" [season=2]" if kind == "series" else "") +
                                   "\n(file numbers can be a range, a list, or both: 100-140,150,160-170)")
    rng, name, season = a
    nums = parse_nums([rng])
    t, n = apply_group(kind, nums, name, season)
    if not t:
        return await reply(update, "❌ None of those file numbers exist (or they are deleted).")
    miss = len(set(nums)) - n
    queue_tmdb(ctx.application, t)
    await reply(update, f"✅ {n} file(s) → {ICON[kind]} {t['name']}  ({ref(t)})" +
                        (f"\n⚠️ {miss} number(s) skipped (missing/deleted)." if miss else "") +
                        "\nUndo with /ungroup <numbers>.")


@admin_only
async def cmd_series(update, ctx):
    await _group_cmd(update, ctx, "series")


@admin_only
async def cmd_collection(update, ctx):
    await _group_cmd(update, ctx, "collection")


@admin_only
async def cmd_movie(update, ctx):
    await _group_cmd(update, ctx, "movie")


def _season_arg(args):
    for a in args:
        m = re.fullmatch(r"season=(\d+)", a, re.I)
        if m:
            return int(m.group(1))
    return None


@admin_only
async def cmd_addto(update, ctx):
    args = ctx.args or []
    if len(args) < 2 or not REF_RE.match(args[0]) or not RANGE_RE.match(args[1]) or not title_by_ref(args[0]):
        return await reply(update, "Usage: /addto *250 300-310 [season=2]   (target: *series, +collection or T#id)")
    t, n = apply_group(None, parse_nums([args[1]]), season=_season_arg(args[2:]), target=title_by_ref(args[0]))
    if not t:
        return await reply(update, "❌ None of those file numbers exist.")
    await reply(update, f"✅ {n} file(s) added to {ICON[t['kind']]} {t['name']}  ({ref(t)})")


@admin_only
async def cmd_merge(update, ctx):
    args = [a for a in (ctx.args or []) if not a.lower().startswith("season=")]
    refs = [title_by_ref(a) for a in args if REF_RE.match(a)]
    if len(args) < 2 or any(r is None for r in refs) or len(refs) != len(args):
        return await reply(update, "Usage: /merge *250 *251 +4 T#57 [season=2]\n"
                                   "Everything in the 2nd, 3rd... title moves into the FIRST one.")
    target, srcs = refs[0], [r for r in refs[1:] if r["id"] != refs[0]["id"]]
    nums = [r["num"] for s in srcs for r in q("SELECT num FROM files WHERE title_id=? AND deleted=0", (s["id"],))]
    t, n = apply_group(None, nums, season=_season_arg(ctx.args), target=target, keep=True)
    if not t:
        return await reply(update, "Nothing to merge.")
    await reply(update, f"✅ {n} file(s) from {len(srcs)} title(s) merged into {ICON[t['kind']]} {t['name']}  ({ref(t)})")


@admin_only
async def cmd_ungroup(update, ctx):
    nums = parse_nums(ctx.args or [])
    if not nums:
        return await reply(update, "Usage: /ungroup 100-140   (puts those files back where data.py had them)")
    for i in range(0, len(nums), 500):
        x(f"UPDATE files SET title_id=g_title_id, season=g_season, episode=g_episode, episode_end=g_episode_end, ovr=0 "
          f"WHERE num IN ({ids_in(nums[i:i + 500])})")
    invalidate()
    assign_numbers()
    await reply(update, f"↩️ {len(nums)} number(s) restored to the original grouping.")


@admin_only
async def cmd_info(update, ctx):
    t = title_by_ref(ctx.args[0]) if ctx.args and REF_RE.match(ctx.args[0]) else resolve_title(ctx, args_text(ctx))
    if not t:
        return await reply(update, "Usage: /info *250   (or open a title first)")
    r = q("SELECT COUNT(*) n, MIN(num) a, MAX(num) b, COALESCE(SUM(ovr),0) o FROM files WHERE title_id=? AND deleted=0", (t["id"],))[0]
    lines = [f"{ICON.get(t['kind'], '🎬')} {t['name']}", f"ref: {ref(t)}   T#{t['id']}   kind: {t['kind']}",
             f"files: {r['n']}   numbers #{r['a']}-#{r['b']}   hand-grouped: {r['o']}",
             f"locked: {'yes' if t['pw_hash'] else 'no'}"]
    if t["kind"] == "series":
        for s in q("SELECT season, COUNT(DISTINCT episode) eps FROM files WHERE title_id=? AND deleted=0 AND season IS NOT NULL "
                   "GROUP BY season ORDER BY season", (t["id"],)):
            lines.append(f"  S{s['season']:02d}: {s['eps']} episodes")
    await reply(update, "\n".join(lines))


async def show_needsnaming(update, ctx):
    rows = q("SELECT t.id, t.name, t.snum, COUNT(f.num) n, MIN(f.num) a, MAX(f.num) b FROM titles t "
             "JOIN files f ON f.title_id=t.id AND f.deleted=0 WHERE t.name LIKE 'Needs naming %' GROUP BY t.id ORDER BY a")
    if not rows:
        return await reply(update, "✅ Nothing is waiting for a name.")
    lines = []
    for r in rows:
        first = q("SELECT orig_name FROM files WHERE num=?", (r["a"],))[0]["orig_name"] or ""
        lines.append(f"*{r['snum']} · #{r['a']}-#{r['b']} ({r['n']} files)  e.g. “{first[:48]}”\n"
                     f"   → /series {r['a']}-{r['b']} Name   or   /merge *<existing> *{r['snum']}")
    await send_chunks(update, lines, f"📛 {len(rows)} runs of numbered files need a series name:\n\n")


async def show_unnamed(update, ctx):
    rows = q("SELECT f.num, f.orig_name FROM files f JOIN titles t ON t.id=f.title_id "
             "WHERE t.name LIKE '\u26a0%' AND f.deleted=0 ORDER BY f.num")
    if not rows:
        return await reply(update, "✅ No unnamed files.")
    runs, cur = [], [rows[0]]
    for r in rows[1:]:
        if r["num"] == cur[-1]["num"] + 1:
            cur.append(r)
        else:
            runs.append(cur)
            cur = [r]
    runs.append(cur)
    runs.sort(key=lambda g: -len(g))
    lines = [f"#{g[0]['num']}-#{g[-1]['num']} ({len(g)} files)  e.g. “{(g[0]['orig_name'] or '(no name)')[:40]}”" for g in runs[:120]]
    await send_chunks(update, lines, f"❓ {len(rows)} unnamed files in {len(runs)} runs (biggest first). "
                                     f"Name a run with /series, /collection or /movie:\n\n")


@admin_only
async def cmd_needsnaming(update, ctx):
    await show_needsnaming(update, ctx)


@admin_only
async def cmd_unnamed(update, ctx):
    await show_unnamed(update, ctx)


# ===================================================================== saving files inside the bot
UNNAMED_TITLE = "\u26a0 Unnamed files (rename me)"
_TG_DEFAULT_NAME = re.compile(r"^(?:video|document|file|vid|img|photo|animation)[ _\-\d.:]*$|^\d{6,}[ _\-\d.]*$", re.I)
_NOT_VIDEO_EXT = {".srt", ".ass", ".sub", ".idx", ".smi", ".pdf", ".epub", ".cbr", ".cbz", ".rar", ".zip", ".7z",
                  ".mobi", ".txt", ".jpg", ".png", ".apk", ".exe", ".iso", ".nfo", ".aac", ".mp3", ".flac", ".m4a"}
BURST = {}


def media_of(msg):
    if msg is None:
        return None
    v, d = getattr(msg, "video", None), getattr(msg, "document", None)
    o = v or d
    if not o:
        return None
    return {"ftype": "video" if v else "document", "file_id": o.file_id, "uid": o.file_unique_id,
            "name": (getattr(o, "file_name", None) or ""), "size": getattr(o, "file_size", None) or 0,
            "mime": getattr(o, "mime_type", None) or ""}


def looks_like_video(m):
    name = m["name"].lower()
    if m["ftype"] == "video" or m["mime"].startswith("video/") or name.endswith(tuple(VIDEO_EXTS) + (".m4", ".szn")):
        return True
    ext = os.path.splitext(name)[1]
    return (m["size"] >= 50 * 1024 * 1024 and ext not in _NOT_VIDEO_EXT
            and not re.fullmatch(r"\.(\d{2,5}|r\d\d|z\d\d|part\d+)", ext)
            and (ext == "" or ext.startswith(".@") or len(ext) > 8 or not ext[1:].isalnum()))


def origin_of(msg):
    """(chat_id, message_id) of the channel message that was forwarded to the bot, if any"""
    o = getattr(msg, "forward_origin", None)
    if o is not None and getattr(o, "type", "") == "channel":
        return o.chat.id, o.message_id
    fc, fm = getattr(msg, "forward_from_chat", None), getattr(msg, "forward_from_message_id", None)
    return (fc.id, fm) if fc is not None and fm else None


def next_fwd_num():
    top = q("SELECT MAX(num) m FROM files")[0]["m"] or 0
    return max(FWD_START, top + 1)


def _series_title(name):
    """existing series for this name: exact key, key without a trailing year, or a near-identical spelling"""
    key = title_key(name)
    rows = q("SELECT * FROM titles WHERE kind='series'")
    keys = {title_key(t["name"]): t for t in rows}
    base = re.sub(r"(?:19|20)\d\d$", "", key)
    for k in (key, base):
        if k and k in keys:
            return keys[k]
    if len(key) >= 7:
        res = process.extractOne(key, list(keys), scorer=fuzz.ratio, score_cutoff=94)
        if res and re.findall(r"\d+", res[0]) == re.findall(r"\d+", key):
            return keys[res[0]]
    return None


def _target_title(tg, defer=False):
    """resolve the session target set with /target (creating the title when given by name)"""
    if tg.get("title_id"):
        r = q("SELECT * FROM titles WHERE id=?", (tg["title_id"],))
        if r:
            return r[0]
    t, _ = get_or_create_title(tg["kind"], tg["name"], defer=defer)
    tg["title_id"] = t["id"]
    return t


def place_file(name, caption, target=None, defer=False):
    """-> (title row, season, episode, episode_end, parsed, created)"""
    p = parse_name(name, fallback=caption)
    created = False
    if target:
        t = _target_title(target, defer=defer)
        if t["kind"] == "series":
            has_ep = p["kind"] == "series" and p["episode"] is not None
            s = target.get("season") or (p["season"] if p["kind"] == "series" and p["season"] is not None else 1)
            if has_ep:
                e, e2 = p["episode"], p["episode_end"]
            else:
                e = lead_number(name) or ((q("SELECT MAX(episode) m FROM files WHERE title_id=? AND season=? AND deleted=0",
                                              (t["id"], s))[0]["m"] or 0) + 1)
                e2 = None
            return t, s, e, e2, p, False
        return t, None, None, None, p, False
    unnamed = (p["title"] == "Unknown" or _TG_DEFAULT_NAME.match(os.path.splitext(name)[0].strip() or "x")
               or (p["kind"] == "movie" and not p["year"] and len(re.sub(r"[^A-Za-z\u0600-\u06FF\u0900-\u0dff]", "", p["title"])) < 3))
    if unnamed:
        t = next(iter(q("SELECT * FROM titles WHERE kind='collection' AND name LIKE '\u26a0 Unnamed%'")), None)
        if not t:
            t, created = get_or_create_title("collection", UNNAMED_TITLE, defer=defer)
        return t, None, None, None, p, created
    if p["kind"] == "series":
        t = _series_title(p["title"])
        if not t:
            t, created = get_or_create_title("series", p["title"], defer=defer)
        return t, p["season"], p["episode"], p["episode_end"], p, created
    t, created = get_or_create_title("movie", p["title"], p["year"], defer=defer)
    return t, None, None, None, p, created


def _find_dup(m, origin):
    dup = q("SELECT num, deleted FROM files WHERE file_uid=?", (m["uid"],))
    if not dup and origin:
        dup = q("SELECT num, deleted FROM files WHERE chat_id=? AND msg_id=?", origin)
    return dup


def ingest_media(msg, source, target=None, origin=None, store=None):
    """save one video/document into the library. No awaits in here, so numbers can never collide."""
    m = media_of(msg)
    if not m or not looks_like_video(m):
        return {"status": "skip", "name": (m or {}).get("name", "")}
    dup = _find_dup(m, origin)
    if dup:
        if dup[0]["deleted"]:
            db.execute("UPDATE files SET deleted=0 WHERE num=?", (dup[0]["num"],))
            invalidate()
            return {"status": "restored", "num": dup[0]["num"]}
        return {"status": "dup", "num": dup[0]["num"]}
    caption = (getattr(msg, "caption", None) or "").split("\n")[0][:200]
    name = m["name"] or caption
    t, s, e, e2, p, created = place_file(name, caption, target, defer=True)
    num = next_fwd_num()
    oc, om = (store or origin) if (store or origin) else (None, None)
    file_id = None if store else m["file_id"]          # stored copies are delivered with copy_message
    db.execute("INSERT INTO files(num,title_id,season,episode,episode_end,g_title_id,g_season,g_episode,g_episode_end,chat_id,msg_id,"
      "size,quality,lang,orig_name,added,file_id,file_uid,ftype,src) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
      (num, t["id"], s, e, e2, t["id"], s, e, e2, oc, om, m["size"], p["quality"], p["lang"], name,
       int(time.time()), file_id, m["uid"], m["ftype"], source))
    invalidate()
    if created or not t.get("snum"):
        assign_numbers()
    t = q("SELECT * FROM titles WHERE id=?", (t["id"],))[0]
    tag = (f"S{s:02d}E{e:02d}" if s is not None and e is not None else "") if t["kind"] == "series" else ""
    return {"status": "ok", "num": num, "title": t, "tag": tag, "unnamed": t["name"].startswith("\u26a0"), "created": created}


def report(app, chat_id, res, label=""):
    """collect results and send ONE summary after a few quiet seconds (forwarding 50 files = 1 message)"""
    b = BURST.setdefault(chat_id, {"items": [], "task": None, "label": label})
    b["items"].append(res)
    if b["task"] is None:
        b["task"] = app.create_task(_flush_burst(app.bot, chat_id))


async def _flush_burst(bot, chat_id):
    await asyncio.sleep(BURST_DELAY)
    db.commit()
    b = BURST.pop(chat_id, None)
    if not b:
        return
    ok = [r for r in b["items"] if r["status"] == "ok"]
    dups = [r for r in b["items"] if r["status"] in ("dup", "restored")]
    skips = [r for r in b["items"] if r["status"] == "skip"]
    lines = [f"{b['label']}📥 Saved {len(ok)}" + (f" · already had {len(dups)}" if dups else "") +
             (f" · skipped {len(skips)}" if skips else "")]
    if ok:
        lines.append(f"numbers #{min(r['num'] for r in ok)}-#{max(r['num'] for r in ok)}")
        groups = {}
        for r in ok:
            groups.setdefault(r["title"]["id"], []).append(r)
        for rs in list(groups.values())[:15]:
            t = rs[0]["title"]
            tags = ", ".join(r["tag"] for r in rs[:4] if r["tag"]) + ("…" if len(rs) > 4 else "")
            lines.append(f"  {ICON.get(t['kind'], '🎬')} {t['name'][:34]} ({ref(t)}) ×{len(rs)} {tags}".rstrip())
        if len(groups) > 15:
            lines.append(f"  … and {len(groups) - 15} more titles")
        n_un = sum(1 for r in ok if r["unnamed"])
        if n_un:
            lines.append(f"❓ {n_un} had no usable name → ⚠ Unnamed. Name what you just sent with:\n"
                         "   /namelast movie Inception (2010)   or   /namelast series Show Name season=1")
    fails = Counter(r.get("store_err") or "unknown error" for r in ok if r.get("store_failed"))
    for why, n in fails.items():
        hint = " (the source is a protected channel - nothing to fix)" if "can't be copied" in why or "protected" in why.lower() else \
               " (check the bot is an admin there with permission to post, and STORAGE_CHANNEL_ID)" if "chat not found" in why.lower() or "not enough rights" in why.lower() or "forbidden" in why.lower() else ""
        lines.append(f"⚠️ {n} file(s) not copied to the storage channel: {why}{hint}. Saved by file id instead - they still work.")
    if dups:
        lines.append("already in library: " + ", ".join(f"#{r['num']}" for r in dups[:12]))
    if skips:
        lines.append("not a video: " + ", ".join((r["name"] or "?")[:24] for r in skips[:5]))
    try:
        await bot.send_message(chat_id, "\n".join(lines))
    except TelegramError:
        pass


_copy_sem = None
_tm_sem = None


async def copy_to_storage(bot, msg):
    """copy an uploaded file into the storage channel; waits out Telegram's flood limits instead of failing"""
    global _copy_sem
    if _copy_sem is None:
        _copy_sem = asyncio.Semaphore(3)
    async with _copy_sem:
        for attempt in range(5):
            try:
                c = await bot.copy_message(chat_id=STORAGE_CHANNEL, from_chat_id=msg.chat_id,
                                           message_id=msg.message_id, read_timeout=30, write_timeout=30,
                                           connect_timeout=10)
                return (STORAGE_CHANNEL, c.message_id), ""
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except TelegramError as e:
                err = (getattr(e, "message", "") or str(e))[:80]
                if "timed out" in err.lower() or "timeout" in err.lower():
                    log.warning("storage channel copy timed out (attempt %d/5)", attempt + 1)
                    await asyncio.sleep(2 ** attempt)
                    continue
                log.warning("storage channel copy failed: %s", e)
                return None, err
    return None, "Timed out after retries"


async def finish_storage_copy(bot, msg, chat_id, num):
    """Copy to storage without delaying ingest; then switch the file row to the permanent copy."""
    store, err = await copy_to_storage(bot, msg)
    if store:
        db.execute("UPDATE files SET chat_id=?, msg_id=?, file_id=NULL WHERE num=?", (store[0], store[1], num))
        db.commit()
        return
    text = f"⚠️ File #{num} was saved, but it was not copied to the storage channel: {err}"
    hint = " (the source is a protected channel - nothing to fix)" if "can't be copied" in err or "protected" in err.lower() else ""
    try:
        await bot.send_message(chat_id, text + hint)
    except TelegramError:
        pass


async def tmdb_match_one(tid, kind, name, year):
    global _tm_sem
    if _tm_sem is None:
        _tm_sem = asyncio.Semaphore(3)
    async with _tm_sem:
        try:
            res = await TM.match("tv" if kind == "series" else "movie", name, year)
            save_meta(tid, res, "ok" if res else "none")
            invalidate()
        except Exception as e:                               # noqa
            log.info("tmdb lookup for %s failed: %s", name, e)
        await asyncio.sleep(0.2)


def queue_tmdb(app, t):
    """a title the bot just created/filled gets its TMDB info right away (one request, in the background)"""
    if app is None or not TM.enabled or not t or t["kind"] not in ("series", "movie") or t.get("nsfw") \
            or str(t["name"]).startswith(("Needs naming", "\u26a0")):
        return
    if q("SELECT 1 FROM tmeta WHERE title_id=? AND (status IN ('ok','manual') OR fetched>?)", (t["id"], int(time.time()) - 30 * 86400)):
        return
    app.create_task(tmdb_match_one(t["id"], t["kind"], t["name"], t.get("year")))


async def ingest_update(update, ctx):
    msg, ud = update.effective_message, ctx.user_data
    origin, m = origin_of(msg), media_of(msg)
    already = _find_dup(m, origin) if m else None
    res = ingest_media(msg, "fwd", target=ud.get("fwd_target"), origin=origin)
    res["store_failed"] = False
    res["store_err"] = ""
    if STORAGE_CHANNEL and m and looks_like_video(m) and not already and res["status"] == "ok":
        ctx.application.create_task(finish_storage_copy(ctx.bot, msg, update.effective_chat.id, res["num"]))
    if res["status"] == "ok":
        if time.time() - ud.get("saved_at", 0) > 10:
            ud["last_saved"] = []
        ud["saved_at"] = time.time()
        ud.setdefault("last_saved", []).append(res["num"])
        queue_tmdb(ctx.application, res["title"])
    report(ctx.application, update.effective_chat.id, res)


async def on_channel_post(update, ctx):
    post = update.channel_post
    if not AUTO_INGEST or post is None or post.chat.id == STORAGE_CHANNEL \
            or (post.chat.id not in CHANNELS and post.chat.id not in INGEST_CHANNELS):
        return
    res = ingest_media(post, "chan", origin=(post.chat.id, post.message_id))
    if res["status"] == "ok":
        queue_tmdb(ctx.application, res["title"])
        for aid in ADMINS:
            report(ctx.application, aid, res, label=f"📡 {CHANNELS.get(post.chat.id, post.chat.title or post.chat.id)}\n")


@admin_only
async def cmd_namelast(update, ctx):
    """/namelast movie Inception (2010) | series Show Name [season=1] | collection Name - re-files what you just uploaded"""
    nums = ctx.user_data.get("last_saved") or []
    args = ctx.args or []
    if not nums or len(args) < 2 or args[0].lower() not in ("movie", "series", "collection"):
        return await reply(update, "Upload or forward the file(s) first, then:\n"
                                   "/namelast movie Inception (2010)\n/namelast series Show Name season=1\n"
                                   "/namelast collection Name\nIt applies to the files you sent in your last batch.")
    kind, season = args[0].lower(), _season_arg(args)
    name = " ".join(a for a in args[1:] if not a.lower().startswith("season=")).strip("\"'")
    t, n = apply_group(kind, nums, name, season)
    if not t:
        return await reply(update, "Those files are gone.")
    queue_tmdb(ctx.application, t)
    await reply(update, f"✅ {n} file(s) filed under {ICON[kind]} {t['name']}  ({ref(t)})")


@admin_only
async def cmd_target(update, ctx):
    """/target *250 [season=2] | series Name | collection Name | movie Name | off"""
    args = ctx.args or []
    if not args:
        tg = ctx.user_data.get("fwd_target")
        return await reply(update, "🎯 Files you forward go to: " + (f"{tg['kind']} “{tg['name']}”" if tg else "auto-detect (no target)") +
                                   "\nSet: /target *250 [season=2]  or  /target series Name [season=1]  or  /target collection Name  or  /target off")
    if args[0].lower() == "off":
        ctx.user_data.pop("fwd_target", None)
        return await reply(update, "🎯 Target off — forwarded files are grouped automatically again.")
    season = _season_arg(args)
    rest = [a for a in args if not a.lower().startswith("season=")]
    if REF_RE.match(rest[0]) and title_by_ref(rest[0]):
        t = title_by_ref(rest[0])
        ctx.user_data["fwd_target"] = {"title_id": t["id"], "kind": t["kind"], "name": t["name"], "season": season}
    elif rest[0].lower() in ("series", "collection", "movie") and len(rest) > 1:
        ctx.user_data["fwd_target"] = {"title_id": None, "kind": rest[0].lower(), "name": " ".join(rest[1:]).strip("\"'"), "season": season}
    else:
        return await reply(update, "Usage: /target *250 [season=2] | series Name | collection Name | movie Name | off")
    tg = ctx.user_data["fwd_target"]
    await reply(update, f"🎯 Target set: {tg['kind']} “{tg['name']}”" + (f" season {season}" if season else "") +
                        ".\nForward the files now (in order, for episodes). /target off when done.")


# ===================================================================== NSFW lock
_nsfw_cache = {}


def nsfw_on(uid):
    """is NSFW mode switched on for this user? (expires on its own after NSFW_SESSION_HOURS)"""
    hit = _nsfw_cache.get(uid)
    if hit and time.time() - hit[0] < 3:
        return hit[1]
    r = q("SELECT nsfw, nsfw_since FROM users WHERE id=?", (uid,))
    on = bool(r and r[0]["nsfw"])
    if on and NSFW_HOURS and time.time() - (r[0]["nsfw_since"] or 0) > NSFW_HOURS * 3600:
        set_nsfw(uid, False)
        on = False
    _nsfw_cache[uid] = (time.time(), on)
    return on


def sfw(rows, uid):
    return rows if nsfw_on(uid) else [r for r in rows if not r.get("nsfw")]


def _nsfw_targets(args):
    """refs, file numbers, or the open title -> title ids"""
    if args and REF_RE.match(args[0]):
        t = title_by_ref(args[0])
        return [t["id"]] if t else []
    if args and RANGE_RE.match(args[0]):
        nums = parse_nums([args[0]])
        out = set()
        for i in range(0, len(nums), 500):
            out |= {r["title_id"] for r in q(f"SELECT DISTINCT title_id FROM files WHERE num IN ({ids_in(nums[i:i + 500])})")}
        return list(out)
    return []


@admin_only
async def cmd_nsfw(update, ctx):
    args = list(ctx.args or [])
    if not args or args[-1].lower() not in ("on", "off"):
        return await reply(update, "Usage: /nsfw *250 on|off   (also +12, T#57 or file numbers like 15770-15964)\n"
                                   "       /nsfw on|off   (the title you have open)")
    flag = 1 if args.pop().lower() == "on" else 0
    if args and FREF_RE.match(args[0]):
        f = franchise_by_ref(args[0])
        if not f:
            return await reply(update, "I could not find that franchise.")
        x("UPDATE franchises SET nsfw=? WHERE id=?", (flag, f["id"]))
        return await reply(update, f"🔞 Franchise “{f['name']}” {'marked NSFW' if flag else 'is no longer NSFW'}.")
    ids = _nsfw_targets(args) if args else ([ctx.user_data["cur_title"]] if ctx.user_data.get("cur_title") else [])
    if not ids:
        return await reply(update, "I could not find that title.")
    for i in range(0, len(ids), 500):
        x(f"UPDATE titles SET nsfw=? WHERE id IN ({ids_in(ids[i:i + 500])})", (flag,))
    invalidate()
    await reply(update, f"🔞 {len(ids)} title(s) {'marked NSFW (hidden unless NSFW mode is on)' if flag else 'are no longer NSFW'}.")


@admin_only
async def cmd_nsfwscan(update, ctx):
    hits = [t for t in all_titles() if not t["nsfw"] and NSFW_RE.search(t["name"])]
    if (ctx.args or [""])[0].lower() == "apply":
        for i in range(0, len(hits), 500):
            x(f"UPDATE titles SET nsfw=1 WHERE id IN ({ids_in([t['id'] for t in hits[i:i + 500]])})")
        invalidate()
        return await reply(update, f"🔞 {len(hits)} title(s) marked NSFW.")
    sample = "\n".join(f"  {ref(t)} {t['name'][:44]}" for t in hits[:25])
    await reply(update, f"🔎 {len(hits)} title(s) look NSFW by name (keywords only).\n{sample}\n\n"
                        "Apply with /nsfwscan apply. Fix mistakes with /nsfw *N off. "
                        "Whole collections: /nsfw +12 on.")


@admin_only
async def cmd_nsfwpass(update, ctx):
    pw = args_text(ctx).strip()
    try:
        await update.effective_message.delete()
    except TelegramError:
        pass
    if pw.lower() == "off":
        x("DELETE FROM meta WHERE key='nsfw_pw'")
        return await update.effective_chat.send_message("🔞 Users can no longer switch NSFW on (admins still can).")
    if len(pw) < 4:
        return await update.effective_chat.send_message("Usage: /nsfwpass <password, min 4 characters>  or  /nsfwpass off")
    x("INSERT OR REPLACE INTO meta(key,val) VALUES('nsfw_pw',?)", (hash_pw(pw),))
    await update.effective_chat.send_message("🔞 NSFW password set. Users unlock NSFW with the 🔞 button + this password.")


@admin_only
async def cmd_nsfwlist(update, ctx):
    rows = [t for t in all_titles() if t["nsfw"]]
    if not rows:
        return await reply(update, "No NSFW titles yet. Try /nsfwscan.")
    await send_chunks(update, [f"{ref(t)} · {t['name'][:50]} ({t['n']} files)" for t in rows[:600]],
                      f"🔞 {len(rows)} NSFW titles:\n\n")


# ===================================================================== TMDB (posters, ratings, genres)
def sync_tmdb_meta(force=False):
    """load tmdb_meta.jsonl (built on your own machine by tmdb_local.py) - streamed, so memory stays flat.
    Matches you fixed by hand with /tmdbfix are never overwritten. Returns the number of titles imported."""
    if not os.path.exists(TMDB_META_PATH):
        return 0
    n, now = 0, int(time.time())
    with open(TMDB_META_PATH, encoding="utf-8") as f:
        head = json.loads(f.readline() or "{}")
        gen = str(head.get("generated", ""))
        cur = q("SELECT val FROM meta WHERE key='tmdb_gen'")
        if not force and cur and cur[0]["val"] == gen:
            return 0
        manual = {r["title_id"] for r in q("SELECT title_id FROM tmeta WHERE status='manual'")}
        with db:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                tid = r["id"]
                if tid in manual:
                    continue
                db.execute("DELETE FROM tgenre WHERE title_id=?", (tid,))
                if r.get("status") == "ok":
                    db.execute("INSERT OR REPLACE INTO tmeta(title_id,tmdb_id,media,name,poster,overview,rating,votes,year,status,fetched) "
                               "VALUES(?,?,?,?,?,?,?,?,?,'ok',?)", (tid, r["tmdb_id"], r["media"], r["name"], r.get("poster"),
                                                                    r.get("overview"), r.get("rating"), r.get("votes"), r.get("year"), now))
                    db.executemany("INSERT OR IGNORE INTO tgenre(title_id,genre) VALUES(?,?)", [(tid, g) for g in r.get("genres", [])])
                else:
                    db.execute("INSERT OR REPLACE INTO tmeta(title_id,status,fetched) VALUES(?,'none',?)", (tid, now))
                n += 1
            db.execute("INSERT OR REPLACE INTO meta(key,val) VALUES('tmdb_gen',?)", (gen,))
    invalidate()
    log.info("tmdb_meta.jsonl imported: %d titles", n)
    return n


TM = TMDB(TMDB_API_KEY, TMDB_TOKEN)
_TODO_SQL = ("SELECT t.id, t.kind, t.name, t.year FROM titles t WHERE t.kind IN ('series','movie') AND t.nsfw=0 "
             "AND t.name NOT LIKE 'Needs naming%' AND t.name NOT LIKE '\u26a0%' "
             "AND EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id AND f.deleted=0) "
             "AND NOT EXISTS (SELECT 1 FROM tmeta m WHERE m.title_id=t.id AND (m.status IN ('ok','manual') OR m.fetched>?)) "
             "LIMIT 60")


def save_meta(tid, res, status="ok"):
    now = int(time.time())
    with db:
        db.execute("DELETE FROM tgenre WHERE title_id=?", (tid,))
        if res:
            db.execute("INSERT OR REPLACE INTO tmeta(title_id,tmdb_id,media,name,poster,overview,rating,votes,year,status,fetched) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (tid, res["tmdb_id"], res["media"], res["name"], res["poster"],
                                                         res["overview"], res["rating"], res["votes"], res["year"], status, now))
            db.executemany("INSERT OR IGNORE INTO tgenre(title_id,genre) VALUES(?,?)", [(tid, g) for g in res["genres"]])
        else:
            db.execute("INSERT OR REPLACE INTO tmeta(title_id,status,fetched) VALUES(?,?,?)", (tid, status, now))


async def tmdb_worker(app):
    """matches every title with TMDB in the background, politely (TMDB_RPS requests/second), forever"""
    if not TM.enabled or os.getenv("TMDB_WORKER", "1") == "0":
        log.info("TMDB: background matcher off (no key, or TMDB_WORKER=0) - using tmdb_meta.jsonl only")
        return
    try:
        await TM.load_genres()
    except Exception as e:                                   # noqa
        log.warning("TMDB genres: %s", e)
    delay = 1.0 / max(TMDB_RPS, 0.5)
    while True:
        try:
            now = int(time.time())
            rows = q(_TODO_SQL, (now - 30 * 86400,))
            if not rows:
                stale = q("SELECT title_id, tmdb_id, media FROM tmeta WHERE status IN ('ok','manual') AND fetched<? LIMIT 20",
                          (now - 170 * 86400,))                # TMDB asks that cached data is refreshed within ~6 months
                for r in stale:
                    save_meta(r["title_id"], await TM.by_id(r["media"], r["tmdb_id"]), "ok")
                    await asyncio.sleep(delay)
                await asyncio.sleep(1 if stale else 600)
                continue
            for r in rows:
                res = await TM.match("tv" if r["kind"] == "series" else "movie", r["name"], r["year"])
                save_meta(r["id"], res, "ok" if res else "none")
                await asyncio.sleep(delay)
            invalidate()
        except asyncio.CancelledError:
            raise
        except Exception as e:                               # noqa
            log.warning("TMDB worker: %s", e)
            await asyncio.sleep(120)


async def reply_card(update, ctx, t, text, rows):
    """like reply(), but with the TMDB poster + plot + rating when we have them (once per title)"""
    ud = ctx.user_data
    m = _cache.get("tmdb_cards", {}).get(t["id"])
    if m is None and not t.get("nsfw"):
        rows_m = q("SELECT poster, overview, rating, year FROM tmeta WHERE title_id=? AND status IN ('ok','manual')", (t["id"],))
        m = rows_m[0] if rows_m else False
        _cache.setdefault("tmdb_cards", {})[t["id"]] = m
    if m is False:
        m = None
    if m and (m["poster"] or m["overview"] or m["rating"]) and ud.get("card_tid") != t["id"]:
        ud["card_tid"] = t["id"]
        genres = ", ".join(r["genre"] for r in q("SELECT genre FROM tgenre WHERE title_id=? ORDER BY genre", (t["id"],)))
        bits = " · ".join(v for v in ((f"⭐ {m['rating']:.1f}" if m["rating"] else ""), str(m["year"] or ""), genres) if v)
        cap = f"{text}\n\n{bits}\n{(m['overview'] or '')[:480]}".strip()
        if m["poster"]:
            try:
                return await update.effective_message.reply_photo(poster_url(m["poster"]), caption=cap[:1020], reply_markup=kb(rows))
            except TelegramError as e:
                log.info("poster skipped: %s", e)
        return await reply(update, cap, rows)
    await reply(update, text, rows)


def poster_url(p):
    """'/abc.jpg' = TMDB path, 'tg:<file id>' = a photo you sent, 'http…' = a link"""
    if p.startswith("tg:"):
        return p[3:]
    return p if p.startswith("http") else IMG + p


def set_meta(tid, poster=None, overview=None, rating=None, year=None, name=None, genres=None, clear_poster=False):
    """hand-written poster/info: stored as status 'manual', so neither /reload nor tmdb_meta.jsonl ever overwrites it"""
    r = q("SELECT * FROM tmeta WHERE title_id=?", (tid,))
    cur = r[0] if r else {}
    new_poster = None if clear_poster else (poster if poster is not None else cur.get("poster"))
    x("INSERT OR REPLACE INTO tmeta(title_id,tmdb_id,media,name,poster,overview,rating,votes,year,status,fetched) "
      "VALUES(?,?,?,?,?,?,?,?,?,'manual',?)",
      (tid, cur.get("tmdb_id"), cur.get("media"), name or cur.get("name"), new_poster,
       overview if overview is not None else cur.get("overview"), rating if rating is not None else cur.get("rating"),
       cur.get("votes") or 0, year if year is not None else cur.get("year"), int(time.time())))
    if genres is not None:
        with db:
            db.execute("DELETE FROM tgenre WHERE title_id=?", (tid,))
            db.executemany("INSERT OR IGNORE INTO tgenre(title_id,genre) VALUES(?,?)", [(tid, g) for g in genres])
    invalidate()


@admin_only
async def cmd_fixnumbers(update, ctx):
    """/fixnumbers  (preview)   /fixnumbers confirm   - renumber files saved inside the bot from FORWARD_NUM_START upward"""
    mine = [r["num"] for r in q("SELECT num FROM files WHERE src IN ('fwd','chan') ORDER BY num")]
    if not mine:
        return await reply(update, "No files were saved inside the bot yet - nothing to renumber.")
    top = q("SELECT MAX(num) m FROM files WHERE src IS NULL OR src NOT IN ('fwd','chan')")[0]["m"] or 0
    start = max(FWD_START, top + 1)
    mapping = {old: start + i for i, old in enumerate(mine)}
    if all(o == n for o, n in mapping.items()):
        return await reply(update, f"✅ Already tidy: #{mine[0]}-#{mine[-1]}.")
    if (ctx.args or [""])[0].lower() != "confirm":
        where = []
        for r in q("SELECT src, chat_id, COUNT(*) c FROM files WHERE src IN ('fwd','chan') GROUP BY src, chat_id ORDER BY c DESC"):
            label = ("auto-saved from channel " + str(CHANNELS.get(r["chat_id"], r["chat_id"]))) if r["src"] == "chan" \
                else "forwarded/uploaded to the bot"
            where.append(f"   {r['c']} × {label}")
        return await reply(update, f"🔢 FORWARD_NUM_START in .env is {FWD_START}.\n"
                                   f"{len(mine)} file(s) saved inside the bot, numbered #{mine[0]}-#{mine[-1]}:\n" + "\n".join(where) +
                                   f"\n\nThey would become #{start}-#{start + len(mine) - 1} (watched marks and history move with them).\n"
                                   "Numbers you sent users earlier would change. Run /fixnumbers confirm to do it.")
    with db:                                              # two steps so no number is ever used twice
        for old, new in mapping.items():
            for tbl in ("files", "watched", "sent"):
                db.execute(f"UPDATE {tbl} SET num=? WHERE num=?", (-new, old))
            db.execute("UPDATE users SET last_file=? WHERE last_file=?", (-new, old))
        for tbl in ("files", "watched", "sent"):
            db.execute(f"UPDATE {tbl} SET num=-num WHERE num<0")
        db.execute("UPDATE users SET last_file=-last_file WHERE last_file<0")
    invalidate()
    await reply(update, f"✅ Renumbered {len(mine)} file(s): #{start}-#{start + len(mine) - 1}.")


def parse_tmdb_arg(tokens):
    """['1399'] / ['tv','1399'] / ['movie','603'] / ['collection','1241'] -> (media or '', id)"""
    toks = list(tokens or [])
    media = ""
    if toks and toks[0].lower() in ("tv", "movie", "collection"):
        media = toks.pop(0).lower()
    return (media, int(toks[0])) if len(toks) == 1 and toks[0].isdigit() else None


def title_row(tid):
    r = q("SELECT * FROM titles WHERE id=?", (tid,))
    return r[0] if r else None


async def apply_tmdb_poster(update, ctx, kind, target, media, tmdb_id):
    """paste a TMDB id -> poster, plot, rating, year and genres are fetched and saved (as a hand-made match)"""
    if not TM.enabled:
        return await reply(update, "TMDB needs a key on this server: put TMDB_API_KEY in .env and restart.")
    try:
        if kind == "f":
            m = media or ("collection" if target["kind"] == "movie" else "tv")
            res = await (TM.collection(tmdb_id) if m == "collection" else TM.by_id(m, tmdb_id))
            x("UPDATE franchises SET poster=?, overview=COALESCE(NULLIF(?, ''), overview) WHERE id=?",
              (("/" + res["poster"].lstrip("/")) if res["poster"] else None, res["overview"], target["id"]))
        else:
            m = media or ("tv" if target["kind"] == "series" else "movie")
            if m == "collection":
                return await reply(update, "Collections are for franchises - use /setposter F#3 collection 1241.")
            res = await TM.by_id(m, tmdb_id)
            save_meta(target["id"], res, "manual")
        invalidate()
    except Exception as e:                                    # noqa
        return await reply(update, f"TMDB said no: {e}")
    await reply(update, f"✅ {target['name']} ← TMDB {m} {tmdb_id}: {res['name']}" + (f" ({res['year']})" if res.get("year") else "") +
                        (f" ⭐{res['rating']:.1f}" if res.get("rating") else "") + ". Open it again to see the new card.")


@admin_only
async def cmd_setposter(update, ctx):
    """/setposter *250  (then send a photo)   /setposter *250 1399   /setposter F#3 collection 1241   /setposter *250 https://…   /setposter *250 off"""
    args, ud = list(ctx.args or []), ctx.user_data
    kind, target = "t", None
    if args and FREF_RE.match(args[0]):
        kind, target = "f", franchise_by_ref(args.pop(0))
    elif args and REF_RE.match(args[0]):
        target = title_by_ref(args.pop(0))
    elif ud.get("view") and ud["view"][0] == "franchise":
        kind, target = "f", get_franchise(ud["view"][1])
    else:
        target = title_by_id(ud.get("cur_title"))
    if not target:
        return await reply(update, "Usage:\n/setposter *250   then send a photo\n/setposter *250 1399   (a TMDB id: poster + plot + genres)\n"
                                   "/setposter *250 tv 1399  or  movie 603\n/setposter F#3 collection 1241   (franchise)\n"
                                   "/setposter *250 https://…/poster.jpg   ·   /setposter *250 off")
    if args and args[0].lower() == "off":
        if kind == "f":
            x("UPDATE franchises SET poster=NULL WHERE id=?", (target["id"],))
        else:
            set_meta(target["id"], clear_poster=True)
        return await reply(update, f"🖼 Poster removed from “{target['name']}”.")
    tm = parse_tmdb_arg(args)
    if tm:
        return await apply_tmdb_poster(update, ctx, kind, target, tm[0], tm[1])
    if args and args[0].lower().startswith("http"):
        if kind == "f":
            x("UPDATE franchises SET poster=? WHERE id=?", (args[0], target["id"]))
        else:
            set_meta(target["id"], poster=args[0])
        return await reply(update, f"🖼 Poster saved for “{target['name']}”.")
    ud["state"] = "poster_wait"
    ud["poster_for"], ud["poster_for_f"] = (None, target["id"]) if kind == "f" else (target["id"], None)
    await reply(update, f"🖼 Send the poster for “{target['name']}” now: a photo, an image link, or a TMDB id (1399, tv 1399, movie 603"
                        f"{', collection 1241' if kind == 'f' else ''}). Home to cancel.", [[BTN_HOME]])


@admin_only
async def cmd_setinfo(update, ctx):
    """/setinfo *250 | rating 7.8 | year 1966 | genres Comedy, Romance | plot Short text | name Better Name"""
    raw = (update.effective_message.text or "").partition(" ")[2]
    parts = [p.strip() for p in raw.split("|")]
    if parts and FREF_RE.match(parts[0]):
        f = franchise_by_ref(parts[0])
        if not f or len(parts) < 2:
            return await reply(update, "Usage: /setinfo F#3 | plot Short text | name New Name")
        for p in parts[1:]:
            key, _, val = p.partition(" ")
            if key.lower() in ("plot", "overview"):
                x("UPDATE franchises SET overview=? WHERE id=?", (val.strip(), f["id"]))
            elif key.lower() == "name":
                x("UPDATE franchises SET name=? WHERE id=?", (val.strip()[:120], f["id"]))
        return await reply(update, f"✅ {f['name']} updated.")
    t = title_by_ref(parts[0]) if parts and REF_RE.match(parts[0]) else None
    if not t or len(parts) < 2:
        return await reply(update, "Usage: /setinfo *250 | rating 7.8 | year 1966 | genres Comedy, Romance | plot Short text\n"
                                   "(any of rating / year / genres / plot / name; use | between them)")
    kw = {}
    for p in parts[1:]:
        key, _, val = p.partition(" ")
        key, val = key.lower(), val.strip()
        try:
            if key == "rating":
                kw["rating"] = float(val)
            elif key == "year":
                kw["year"] = int(val)
            elif key == "genres":
                kw["genres"] = [g.strip().title() for g in val.split(",") if g.strip()]
            elif key in ("plot", "overview"):
                kw["overview"] = val
            elif key == "name":
                kw["name"] = val
            else:
                return await reply(update, f"I don't know “{key}”. Use rating, year, genres, plot or name.")
        except ValueError:
            return await reply(update, f"“{key} {val}” is not a valid value.")
    set_meta(t["id"], **kw)
    await reply(update, f"✅ {t['name']}: " + ", ".join(f"{k} saved" for k in kw) + ". Open the title to see the card.")


@admin_only
async def cmd_tmdbstatus(update, ctx):
    st = {r["status"]: r["c"] for r in q("SELECT status, COUNT(*) c FROM tmeta GROUP BY status")}
    todo = len(q(_TODO_SQL.replace("LIMIT 60", "LIMIT 100000"), (int(time.time()) - 30 * 86400,)))
    await reply(update, f"🎞 TMDB\nmatched: {st.get('ok', 0)} (+{st.get('manual', 0)} by hand)\nno match: {st.get('none', 0)}\n"
                        f"waiting: {todo}  (titles tmdb_local.py has not covered yet)\n"
                        f"key on this server: {'yes' if TM.enabled else 'no (tmdb_meta.jsonl only; /tmdbfix and /tmdbsync need a key)'}\n"
                        "Wrong match? /tmdbfix *250 tv 1399   ·   retry one: /tmdbsync *250")


@admin_only
async def cmd_tmdbsync(update, ctx):
    if not TM.enabled:
        return await reply(update, "TMDB is off. Add TMDB_API_KEY (or TMDB_TOKEN) to .env and restart.")
    args = ctx.args or []
    if args and REF_RE.match(args[0]):
        t = title_by_ref(args[0])
        if not t or t["kind"] not in ("series", "movie"):
            return await reply(update, "Only series and movies are matched.")
        res = await TM.match("tv" if t["kind"] == "series" else "movie", t["name"], t["year"])
        save_meta(t["id"], res, "ok" if res else "none")
        invalidate()
        return await reply(update, f"✅ matched: {res['name']} ({res['year']}) tmdb {res['tmdb_id']}" if res else "😕 no close match found. Use /tmdbfix.")
    n = x("DELETE FROM tmeta WHERE status='none'").rowcount
    await reply(update, f"🔁 {n} unmatched title(s) queued for another try (the background matcher picks them up).")


@admin_only
async def cmd_tmdbfix(update, ctx):
    args = ctx.args or []
    if len(args) != 3 or not REF_RE.match(args[0]) or args[1].lower() not in ("tv", "movie") or not args[2].isdigit():
        return await reply(update, "Usage: /tmdbfix *250 tv 1399   (find the id in the TMDB page URL: themoviedb.org/tv/1399)")
    t = title_by_ref(args[0])
    if not t:
        return await reply(update, "I could not find that title.")
    try:
        res = await TM.by_id(args[1].lower(), int(args[2]))
    except Exception as e:                                   # noqa
        return await reply(update, f"TMDB said no: {e}")
    save_meta(t["id"], res, "manual")
    invalidate()
    await reply(update, f"✅ {t['name']} → {res['name']} ({res['year']}) ⭐{res['rating']:.1f}")


# ===================================================================== browse by genre + filters
_BKIND = {"movie": "t.kind='movie'", "series": "t.kind='series'", "all": "t.kind IN ('movie','series')"}
_SORTS = [("rating", "⭐ Top rated"), ("new", "🆕 Newest"), ("az", "🔤 A-Z")]
_ORDER = {"rating": "(m.votes>=20) DESC, m.rating DESC, m.votes DESC", "new": "m.year DESC, m.rating DESC", "az": "t.name COLLATE NOCASE"}
_DECADES = [("", "Any year"), ("2020", "2020s"), ("2010", "2010s"), ("2000", "2000s"), ("1990", "1990s"), ("old", "Older")]
_QUALS = ["", "2160p", "1080p", "720p", "480p"]


def lang_options():
    if "langs" not in _cache:
        cnt = Counter()
        for r in q("SELECT lang, COUNT(*) c FROM files WHERE deleted=0 AND lang IS NOT NULL GROUP BY lang"):
            for lg in r["lang"].split("/"):
                cnt[lg] += r["c"]
        _cache["langs"] = [lg for lg, _ in cnt.most_common(8)]
    return _cache["langs"]


def browse_from(uid, kind, genre, decade, lang, qual):
    sql, params = "FROM titles t JOIN tmeta m ON m.title_id=t.id", []
    if genre:
        sql += " JOIN tgenre g ON g.title_id=t.id AND g.genre=?"
        params.append(genre)
    sql += f" WHERE m.status IN ('ok','manual') AND {_BKIND[kind]}"
    if not nsfw_on(uid):
        sql += " AND t.nsfw=0"
    if decade == "old":
        sql += " AND m.year < 1990"
    elif decade:
        sql += f" AND m.year BETWEEN {int(decade)} AND {int(decade) + 9}"
    sql += " AND EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id AND f.deleted=0"
    if lang:
        sql += " AND f.lang LIKE ?"
        params.append(f"%{lang}%")
    if qual:
        sql += " AND f.quality=?"
        params.append(qual)
    return sql + ")", params


@view("browse")
async def render_browse(update, ctx):
    ud = ctx.user_data
    st = {r["status"]: r["c"] for r in q("SELECT status, COUNT(*) c FROM tmeta GROUP BY status")}
    ud["map"] = {"🎬 Movies": ("bkind", "movie"), "📺 Series": ("bkind", "series"), "🗂 Everything": ("bkind", "all"),
                 "⭐ Top rated overall": ("genre", "all", ""), "🆕 Newest overall": ("gnew",)}
    note = "" if st.get("ok") or st.get("manual") else "\n⚠️ Genres need TMDB data - it is still being matched in the background."
    await reply(update, f"🎭 Browse by genre, year, language and quality.\nChoose what to browse:{note}",
                [["🎬 Movies", "📺 Series"], ["🗂 Everything"], ["⭐ Top rated overall", "🆕 Newest overall"], [BTN_BACK, BTN_HOME]])


@view("genres")
async def render_genres(update, ctx, kind):
    uid, ud = update.effective_user.id, ctx.user_data
    sql, params = browse_from(uid, kind, "", "", "", "")
    rows = q(f"SELECT g.genre, COUNT(DISTINCT t.id) c {sql.replace('FROM titles t JOIN tmeta m ON m.title_id=t.id', 'FROM titles t JOIN tmeta m ON m.title_id=t.id JOIN tgenre g ON g.title_id=t.id', 1)} "
             f"GROUP BY g.genre ORDER BY c DESC", params)
    ud["map"], btns = {}, []
    for r in rows:
        lab = f"{r['genre']} ({r['c']})"
        ud["map"][lab] = ("genre", kind, r["genre"])
        btns.append(lab)
    if not btns:
        return await reply(update, "No genre data yet — TMDB matching is still running (or not configured).", [[BTN_BACK, BTN_HOME]])
    ud["map"]["⭐ All, top rated"] = ("genre", kind, "")
    await reply(update, f"🎭 Pick a genre ({sum(r['c'] for r in rows)} genre tags):", chunk(btns, 2) + [["⭐ All, top rated"], [BTN_BACK, BTN_HOME]])


@view("gres")
async def render_gres(update, ctx, kind, genre, sort, decade, lang, qual, page):
    uid, ud = update.effective_user.id, ctx.user_data
    sql, params = browse_from(uid, kind, genre, decade, lang, qual)
    total = q("SELECT COUNT(DISTINCT t.id) c " + sql, params)[0]["c"]
    pages = max(1, math.ceil(total / PAGE))
    page = min(max(page, 0), pages - 1)
    ids = q(f"SELECT DISTINCT t.id id, m.rating rating, m.year yr, t.name nm {sql} ORDER BY {_ORDER[sort]} LIMIT ? OFFSET ?",
            params + [PAGE, page * PAGE])
    ud["map"], used, rows = {}, set(), []
    ud.pop("card_tid", None)
    for r in ids:
        t = title_by_id(r["id"])
        if not t:
            continue
        lab = title_label(dict(t, rating=r["rating"]), used)
        ud["map"][lab] = ("title", t["id"])
        rows.append([lab])
    rows += nav_rows(page, pages)

    def ctl(prefix, field, value, text, current):
        lab = f"{'✅ ' if current == value else ''}{text}"
        ud["map"][lab] = ("gset", field, value)
        return lab
    rows.append([ctl("", "sort", v, t_, sort) for v, t_ in _SORTS])
    dec = [ctl("", "decade", v, t_, decade) for v, t_ in _DECADES]
    rows += [dec[:3], dec[3:]]
    langs = [""] + lang_options()
    nl = langs[(langs.index(lang) + 1) % len(langs)] if lang in langs else ""
    nq = _QUALS[(_QUALS.index(qual) + 1) % len(_QUALS)] if qual in _QUALS else ""
    l1, l2 = f"🗣 Language: {lang or 'any'}", f"🎞 Quality: {qual or 'any'}"
    ud["map"][l1] = ("gset", "lang", nl)
    ud["map"][l2] = ("gset", "qual", nq)
    rows.append([l1, l2])
    rows.append([BTN_BACK, BTN_HOME])
    what = {"movie": "🎬 Movies", "series": "📺 Series", "all": "🗂 Everything"}[kind]
    await reply(update, f"🎭 {what}{' · ' + genre if genre else ''} — {total} titles\nPage {page + 1}/{pages}  (tap the language/quality buttons to cycle)", rows)


# ===================================================================== auto-delete
def autodel_secs():
    v = q("SELECT val FROM meta WHERE key='autodel_hours'")
    return int((float(v[0]["val"]) if v else AUTO_DELETE_HOURS) * 3600)


async def autodel_worker(app):
    """deletes delivered files from users' chats when their time is up (survives restarts: the schedule lives in SQLite)"""
    while True:
        await asyncio.sleep(60)
        try:
            for r in q("SELECT rowid rid, chat_id, msg_id FROM autodel WHERE due<=? LIMIT 200", (int(time.time()),)):
                try:
                    await app.bot.delete_message(r["chat_id"], r["msg_id"])
                except RetryAfter as e:
                    await asyncio.sleep(e.retry_after + 1)
                    continue
                except TelegramError:
                    pass                                  # already gone / too old / user blocked the bot
                x("DELETE FROM autodel WHERE rowid=?", (r["rid"],))
                await asyncio.sleep(0.05)
        except asyncio.CancelledError:
            raise
        except Exception as e:                           # noqa
            log.warning("autodelete worker: %s", e)


@admin_only
async def cmd_autodelete(update, ctx):
    args = ctx.args or []
    if args:
        v = args[0].lower()
        try:
            hours = 0.0 if v == "off" else float(v)
        except ValueError:
            return await reply(update, "Usage: /autodelete 24   (hours)  or  /autodelete off")
        x("INSERT OR REPLACE INTO meta(key,val) VALUES('autodel_hours',?)", (str(max(hours, 0)),))
    s = autodel_secs()
    pending = q("SELECT COUNT(*) c FROM autodel")[0]["c"]
    await reply(update, f"🗑 Auto-delete: {'off' if not s else f'{s / 3600:g} h after delivery'}"
                        f"{'' if AUTO_DELETE_ADMINS else ' (admins are exempt)'}\n{pending} file(s) waiting to be deleted.")


async def cmd_about(update, ctx):
    await reply(update, "ℹ️ Movie & TV library bot.\n\n" + NOTICE + "\nMetadata and posters: themoviedb.org")


# ===================================================================== cartoons & franchises
FREF_RE = re.compile(r"^[fF]\s*#\s*(\d+)$")
SECTION_ALIASES = {"season": "season", "seasons": "season", "series": "series", "tv": "series",
                   "movie": "movie", "movies": "movie", "film": "movie", "films": "movie", "extra": "extra", "extras": "extra"}
SECTION_ORDER = {"cartoon": ["season", "series", "movie", "extra"], "movie": ["movie", "series", "season", "extra"]}
SECTION_ICON = {"season": "📺", "series": "📺", "movie": "🎬", "extra": "🎁"}
SECTION_NAME = {"season": "seasons", "series": "TV series", "movie": "movies", "extra": "extras"}
F_ICON = {"cartoon": "🎨", "movie": "🎞"}


def franchise_by_ref(tok):
    m = FREF_RE.match((tok or "").strip())
    return get_franchise(int(m.group(1))) if m else None


def get_franchise(fid):
    r = q("SELECT * FROM franchises WHERE id=?", (fid,)) if fid else []
    return r[0] if r else None


def ordered_items(f):
    order = {s: i for i, s in enumerate(SECTION_ORDER[f["kind"]])}
    items = q("SELECT * FROM fitems WHERE fid=?", (f["id"],))
    items.sort(key=lambda r: (order.get(r["section"], 9), r["pos"], r["id"]))
    return items


def item_name(it):
    if it["label"]:
        return it["label"]
    if it["title_id"]:
        t = title_by_id(it["title_id"]) or title_row(it["title_id"])
        return (t["name"] if t else "(removed)") + (f" · Season {it['season']}" if it["season"] is not None else "")
    return f"Files {it['nums']}"


def letter_for(nk):
    c = nk[:1]
    return c.upper() if c.isascii() and c.isalpha() else "#"


def listing_entries(uid, scope):
    """what the Cartoons A-Z / Franchises A-Z pages list: franchises, plus (for cartoons) cartoon titles that are not in one"""
    on = nsfw_on(uid)
    ents = [{"nk": norm(f["name"]), "f": f} for f in
            q("SELECT f.*, (SELECT COUNT(*) FROM fitems i WHERE i.fid=f.id) n FROM franchises f WHERE f.kind=?", (scope,))
            if on or not f["nsfw"]]
    if scope == "cartoon":
        used = {r["title_id"] for r in q("SELECT DISTINCT i.title_id FROM fitems i JOIN franchises f ON f.id=i.fid "
                                         "WHERE f.kind='cartoon' AND i.title_id IS NOT NULL")}
        ents += [{"nk": t["nk"], "t": t} for t in sfw(all_titles(), uid) if t.get("cartoon") and t["id"] not in used]
    ents.sort(key=lambda e: e["nk"])
    return ents


@view("fletters")
async def render_fletters(update, ctx, scope):
    uid, ud = update.effective_user.id, ctx.user_data
    ents = listing_entries(uid, scope)
    head = "🎨 Cartoons A-Z" if scope == "cartoon" else "🎞 Movie franchises A-Z"
    if not ents:
        hint = ("\nAdmin: /franchise new cartoon Name   or   /cartoon *250 on" if scope == "cartoon"
                else "\nAdmin: /franchise new movie Name") if is_admin(uid) else ""
        return await reply(update, f"{head}\nNothing here yet.{hint}", [[BTN_BACK, BTN_HOME]])
    cnt = Counter(letter_for(e["nk"]) for e in ents)
    ud["map"], btns = {}, []
    for c in sorted(cnt, key=lambda c: (c == "#", c)):
        lab = f"{c} ({cnt[c]})"
        ud["map"][lab] = ("fletter", scope, c)
        btns.append(lab)
    await reply(update, f"{head} — {len(ents)} entries. Pick a letter:", chunk(btns, 4) + [[BTN_BACK, BTN_HOME]])


def visible_person_items(credits, uid):
    items = _in_library(credits)
    visible = []
    for item in items:
        title = title_by_id(item[5])
        if title and (nsfw_on(uid) or not title.get("nsfw")):
            visible.append(item)
    return visible


@view("filmo_letters")
async def render_filmo_letters(update, ctx):
    ud, uid = ctx.user_data, update.effective_user.id
    counts = Counter()
    people = {}
    for p in q("SELECT id, name, credits FROM person WHERE credits IS NOT NULL"):
        n = len(visible_person_items(json.loads(p["credits"]), uid))
        if n >= 3:
            people[p["id"]] = (p["name"], n)
            counts[letter_for(norm(p["name"]))] += 1
    ud["map"], btns = {}, []
    for c in sorted(counts, key=lambda c: (c == "#", c)):
        lab = f"{c} ({counts[c]})"
        ud["map"][lab] = ("filmo_letter", c)
        btns.append(lab)
    if not btns:
        return await reply(update, "🎭 No performers with 3+ matching titles yet. Search an actor's name to add them.",
                           [[BTN_FILMO_SEARCH], [BTN_BACK, BTN_HOME]])
    await reply(update, f"🎭 Performers A-Z — {len(people)} with 3+ titles:",
                chunk(btns, 4) + [[BTN_FILMO_SEARCH], [BTN_BACK, BTN_HOME]])


@view("filmo_letter")
async def render_filmo_letter(update, ctx, letter, page):
    ud, uid = ctx.user_data, update.effective_user.id
    people = []
    for p in q("SELECT id, name, credits FROM person WHERE credits IS NOT NULL"):
        if letter_for(norm(p["name"])) != letter:
            continue
        n = len(visible_person_items(json.loads(p["credits"]), uid))
        if n >= 3:
            people.append((p["id"], p["name"], n))
    people.sort(key=lambda p: norm(p[1]))
    pages = max(1, math.ceil(len(people) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], rows, used = {}, [], set()
    page_people = people[page * PAGE:(page + 1) * PAGE]
    for pid, name, count in page_people:
        lab = f"🎭 {name} · {count} titles"
        if lab in used:
            lab += f" #{pid}"
        used.add(lab)
        ud["map"][lab] = ("filmo_person", pid)
        rows.append([lab])
    await reply(update, f"🎭 {letter} — {len(people)} performer(s)\nPage {page + 1}/{pages}",
                rows + nav_rows(page, pages) + [[BTN_BACK, BTN_HOME]])


@view("filmo_person")
async def render_filmo_person(update, ctx, pid, page):
    ud, uid = ctx.user_data, update.effective_user.id
    p = q("SELECT * FROM person WHERE id=?", (pid,))
    if not p:
        return await reply(update, "Not found.", [[BTN_HOME]])
    items = visible_person_items(json.loads(p[0]["credits"]), uid)
    pages = max(1, math.ceil(len(items) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], rows, used = {}, [], set()
    for media, tmdb_id, name, year, order, tid in items[page * PAGE:(page + 1) * PAGE]:
        t = title_by_id(tid)
        if not t:
            continue
        lab = title_label(t, used)
        ud["map"][lab] = ("title", tid)
        rows.append([lab])
    head = f"🎭 {p[0]['name']} — {len(items)} title(s) in your library\nPage {page + 1}/{pages}"
    reply_rows = rows + nav_rows(page, pages) + [[BTN_BACK, BTN_HOME]]
    if p[0]["photo"]:
        try:
            await update.effective_message.reply_photo(
                poster_url(p[0]["photo"]), caption=head, reply_markup=kb(reply_rows))
            return
        except TelegramError as e:
            log.info("performer photo skipped: %s", e)
    await reply(update, head, reply_rows)


@view("flist")
async def render_flist(update, ctx, scope, letter, page):
    uid, ud = update.effective_user.id, ctx.user_data
    ents = [e for e in listing_entries(uid, scope) if letter_for(e["nk"]) == letter]
    pages = max(1, math.ceil(len(ents) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], used, rows = {}, set(), []
    ud.pop("card_tid", None)
    for e in ents[page * PAGE:(page + 1) * PAGE]:
        if "f" in e:
            f = e["f"]
            name = f["name"] if len(f["name"]) <= 34 else f["name"][:33] + "…"
            lab = f"{F_ICON[f['kind']]} {name} · {f['n']} items"
            if lab in used:
                lab += f" F#{f['id']}"
            used.add(lab)
            ud["map"][lab] = ("franchise", f["id"])
        else:
            lab = title_label(e["t"], used)
            ud["map"][lab] = ("title", e["t"]["id"])
        rows.append([lab])
    head = "🎨 Cartoons" if scope == "cartoon" else "🎞 Franchises"
    await reply(update, f"{head} “{letter}” — {len(ents)} entries\nPage {page + 1}/{pages}",
                rows + nav_rows(page, pages) + [[BTN_BACK, BTN_HOME]])


async def reply_fcard(update, ctx, f, text, rows):
    ud = ctx.user_data
    key = f"F{f['id']}"
    if (f.get("poster") or f.get("overview")) and ud.get("card_tid") != key:
        ud["card_tid"] = key
        cap = text + (f"\n\n{f['overview'][:600]}" if f.get("overview") else "")
        if f.get("poster"):
            try:
                return await update.effective_message.reply_photo(poster_url(f["poster"]), caption=cap[:1020], reply_markup=kb(rows))
            except TelegramError as e:
                log.info("franchise poster skipped: %s", e)
        return await reply(update, cap[:3900], rows)
    await reply(update, text, rows)


@view("franchise")
async def render_franchise(update, ctx, fid, page):
    uid, ud = update.effective_user.id, ctx.user_data
    f = get_franchise(fid)
    if not f or (f["nsfw"] and not nsfw_on(uid)):
        return await reply(update, "Not found.", [[BTN_HOME]])
    ud["cur_franchise"] = fid
    on = nsfw_on(uid)
    items = []
    for it in ordered_items(f):
        t = title_by_id(it["title_id"]) if it["title_id"] else None
        if t and t.get("nsfw") and not on:
            continue
        items.append(it)
    pages = max(1, math.ceil(len(items) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], rows = {}, []
    for idx, it in enumerate(items[page * PAGE:(page + 1) * PAGE], page * PAGE + 1):
        lab = f"{SECTION_ICON[it['section']]} {idx}. {item_name(it)}"[:60]
        ud["map"][lab] = ("fitem", it["id"])
        rows.append([lab])
    cnt = Counter(i["section"] for i in items)
    bits = " · ".join(f"{cnt[s]} {SECTION_NAME[s]}" for s in SECTION_ORDER[f["kind"]] if cnt[s]) or "empty so far"
    text = f"{F_ICON[f['kind']]} {f['name']}  (F#{f['id']})\n{bits}" + (f"\nPage {page + 1}/{pages}" if pages > 1 else "")
    rows += nav_rows(page, pages)
    if is_admin(uid):
        rows += [[BTN_F_ADD, BTN_F_SEASON], [BTN_F_RENAME, BTN_F_POSTER], [BTN_F_DEL, BTN_F_COLL]]
    rows.append([BTN_BACK, BTN_HOME])
    await reply_fcard(update, ctx, f, text, rows)


@view("frange")
async def render_frange(update, ctx, iid, page):
    uid, ud = update.effective_user.id, ctx.user_data
    it = q("SELECT * FROM fitems WHERE id=?", (iid,))
    if not it:
        return await reply(update, "Not found.", [[BTN_HOME]])
    it = it[0]
    nums = sorted(set(parse_nums([it["nums"]])))
    files = []
    for i in range(0, len(nums), 500):
        files += q(FILE_Q + f"WHERE f.deleted=0 AND f.num IN ({ids_in(nums[i:i + 500])})")
    on = nsfw_on(uid)
    files = sorted((f for f in files if on or not f.get("nsfw")), key=lambda f: f["num"])
    pages = max(1, math.ceil(len(files) / PAGE))
    page = min(max(page, 0), pages - 1)
    ud["map"], rows = {}, []
    for f in files[page * PAGE:(page + 1) * PAGE]:
        lab = collection_label(f)
        ud["map"][lab] = ("file", f["num"])
        rows.append([lab])
    await reply(update, f"🎁 {item_name(it)} — {len(files)} file(s). Tap one to receive it.\nPage {page + 1}/{pages}",
                rows + nav_rows(page, pages) + [[BTN_BACK, BTN_HOME]])


def _add_item(fid, section, title_id=None, season=None, nums=None, label=None, at=None):
    top = q("SELECT COALESCE(MAX(pos),0) m FROM fitems WHERE fid=? AND section=?", (fid, section))[0]["m"]
    pos = top + 1
    if at is not None and 1 <= at <= top:
        x("UPDATE fitems SET pos=pos+1 WHERE fid=? AND section=? AND pos>=?", (fid, section, at))
        pos = at
    x("INSERT INTO fitems(fid,section,pos,label,title_id,season,nums) VALUES(?,?,?,?,?,?,?)",
      (fid, section, pos, label, title_id, season, nums))


def _need_franchise(ctx, args):
    """(franchise, remaining args): an explicit F#3 first, else the one you have open / created last"""
    if args and FREF_RE.match(args[0]):
        return franchise_by_ref(args[0]), args[1:]
    v = ctx.user_data.get("view")
    fid = v[1] if v and v[0] == "franchise" else ctx.user_data.get("cur_franchise")
    return get_franchise(fid), args


def build_export():
    """Build the Excel export without blocking the Telegram event loop."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Titles"
    ws.append(["Ref", "Type", "Name", "Year", "Files", "Episodes", "Rating", "Genres", "Locked", "NSFW", "Cartoon", "TMDB status"])
    for t in all_titles():
        m = q("SELECT rating, status FROM tmeta WHERE title_id=?", (t["id"],))
        genres = ", ".join(r["genre"] for r in q("SELECT genre FROM tgenre WHERE title_id=? ORDER BY genre", (t["id"],)))
        ws.append([ref(t), t["kind"], t["name"], t["year"], t["n"], t["eps"] if t["kind"] == "series" else "",
                   m[0]["rating"] if m else "", genres, "yes" if t["pw_hash"] else "", "yes" if t["nsfw"] else "",
                   "yes" if t["cartoon"] else "", m[0]["status"] if m else ""])
    fs = wb.create_sheet("Franchises")
    fs.append(["Ref", "Kind", "Name", "Items", "NSFW"])
    for f in q("SELECT f.*, (SELECT COUNT(*) FROM fitems i WHERE i.fid=f.id) n FROM franchises f ORDER BY f.name"):
        fs.append([f"F#{f['id']}", f["kind"], f["name"], f["n"], "yes" if f["nsfw"] else ""])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    buf.name = f"library_{time.strftime('%Y%m%d')}.xlsx"
    return buf, len(all_titles())


async def send_export(bot, chat_id):
    try:
        buf, title_count = await asyncio.to_thread(build_export)
        await bot.send_document(chat_id=chat_id, document=buf,
                                filename=buf.name, caption=f"📊 {title_count} titles")
    except Exception as e:
        log.warning("Excel export failed: %s", e)
        try:
            await bot.send_message(chat_id, f"⚠️ Excel export failed: {e}")
        except TelegramError:
            pass


@admin_only
async def cmd_export(update, ctx):
    """/export - every title and franchise as an Excel file"""
    await reply(update, "📊 Preparing the Excel file...")
    ctx.application.create_task(send_export(ctx.bot, update.effective_chat.id))


@admin_only
async def cmd_franchise(update, ctx):
    args = list(ctx.args or [])
    if args and args[0].lower() == "new":
        if len(args) < 3 or args[1].lower() not in ("movie", "cartoon"):
            return await reply(update, "Usage: /franchise new cartoon Avatar The Last Airbender\n       /franchise new movie Harry Potter")
        kind, name = args[1].lower(), " ".join(args[2:]).strip("\"'")
        dup = next((r for r in q("SELECT * FROM franchises WHERE kind=?", (kind,)) if norm(r["name"]) == norm(name)), None)
        fid = dup["id"] if dup else x("INSERT INTO franchises(name,kind,added) VALUES(?,?,?)", (name, kind, int(time.time()))).lastrowid
        ctx.user_data["cur_franchise"] = fid
        return await reply(update, f"{F_ICON[kind]} {'Already exists' if dup else 'Created'}: {name}  (F#{fid})\n\nNow add things, in order:\n"
                                   f"/fadd F#{fid} {'season *250 season=1' if kind == 'cartoon' else 'movie T#57 T#58 T#59'}\n"
                                   f"/fadd F#{fid} {'movie T#60' if kind == 'cartoon' else 'series *251'}\n"
                                   f"/fadd F#{fid} extra 5000-5010 Deleted scenes\n/fshow F#{fid}   to check it   ·   /setposter F#{fid} {'tv 1399' if kind == 'cartoon' else 'collection 1241'}")
    rows = q("SELECT f.*, (SELECT COUNT(*) FROM fitems i WHERE i.fid=f.id) n FROM franchises f ORDER BY f.kind, f.name")
    if not rows:
        return await reply(update, "No franchises yet.\n/franchise new cartoon Name   ·   /franchise new movie Name")
    await send_chunks(update, [f"F#{r['id']} {F_ICON[r['kind']]} {r['name']} — {r['n']} items{' 🔞' if r['nsfw'] else ''}" for r in rows],
                      "Franchises:\n\n")


@admin_only
async def cmd_fadd(update, ctx):
    """/fadd [F#3] movie|season|series|extra  <*250 | +12 | T#57 ...> [season=N] [at=N]  [label]   or   <file range> [label]"""
    f, args = _need_franchise(ctx, list(ctx.args or []))
    sec = SECTION_ALIASES.get(args[0].lower()) if args else None
    if not f or not sec or len(args) < 2:
        return await reply(update, "Usage: /fadd F#3 movie T#57 T#58 T#59      (movies, in order)\n"
                                   "       /fadd F#3 season *250 season=1      (one season of a series)\n"
                                   "       /fadd F#3 series *251               (a whole TV series)\n"
                                   "       /fadd F#3 extra 5000-5010 Deleted scenes   (loose files)\n"
                                   "Options: at=2 puts it at position 2 of that section.")
    rest, season, at = [], None, None
    for a in args[1:]:
        m = re.fullmatch(r"(season|at)=(\d+)", a, re.I)
        if m:
            season, at = (int(m.group(2)), at) if m.group(1).lower() == "season" else (season, int(m.group(2)))
        else:
            rest.append(a)
    refs = []
    while rest and REF_RE.match(rest[0]):
        refs.append(rest.pop(0))
    label = " ".join(rest).strip("\"'") or None
    added = []
    if refs:
        titles = [title_by_ref(r) for r in refs]
        if any(t is None for t in titles):
            return await reply(update, "I could not find: " + ", ".join(r for r, t in zip(refs, titles) if t is None))
        for t in titles:
            _add_item(f["id"], sec, title_id=t["id"], season=season, label=label if len(titles) == 1 else None,
                      at=(at + len(added)) if at else None)
            added.append(t["name"] + (f" · Season {season}" if season is not None else ""))
    elif rest and RANGE_RE.match(rest[0]):
        nums = parse_nums([rest[0]])
        n = len(files_in(sorted(set(nums))))
        if not n:
            return await reply(update, "None of those file numbers exist.")
        _add_item(f["id"], sec, nums=rest[0], label=" ".join(rest[1:]).strip("\"'") or SECTION_NAME[sec].title(), at=at)
        added.append(f"{n} file(s) {rest[0]}")
    else:
        return await reply(update, "After the section give titles (*250, +12, T#57) or file numbers (5000-5010).")
    await reply(update, f"✅ {F_ICON[f['kind']]} {f['name']} ← " + "; ".join(added) + f"\n/fshow F#{f['id']}  to see the order")


@admin_only
async def cmd_fshow(update, ctx):
    f, _ = _need_franchise(ctx, list(ctx.args or []))
    if not f:
        return await reply(update, "Usage: /fshow F#3")
    items = ordered_items(f)
    lines = []
    for i, it in enumerate(items, 1):
        t = title_by_id(it["title_id"]) if it["title_id"] else None
        lines.append(f"{i}. {SECTION_ICON[it['section']]} [{it['section']} {it['pos']}] {item_name(it)}" + (f"  ({ref(t)})" if t else ""))
    await send_chunks(update, lines or ["(empty)"], f"{F_ICON[f['kind']]} {f['name']}  (F#{f['id']}, {f['kind']}){' 🔞' if f['nsfw'] else ''}\n\n")


@admin_only
async def cmd_fmove(update, ctx):
    """/fmove F#3 4 1   (item 4 -> position 1 of its section)   /fmove F#3 4 extra   (item 4 -> the extras section)"""
    f, args = _need_franchise(ctx, list(ctx.args or []))
    if not f or len(args) != 2 or not args[0].isdigit():
        return await reply(update, "Usage: /fmove F#3 <item number from /fshow> <new position | section>")
    items = ordered_items(f)
    n = int(args[0])
    if not 1 <= n <= len(items):
        return await reply(update, f"There are {len(items)} items.")
    it = items[n - 1]
    target = SECTION_ALIASES.get(args[1].lower())
    if target:
        top = q("SELECT COALESCE(MAX(pos),0) m FROM fitems WHERE fid=? AND section=?", (f["id"], target))[0]["m"]
        x("UPDATE fitems SET section=?, pos=? WHERE id=?", (target, top + 1, it["id"]))
        sec_items = [i for i in ordered_items(f) if i["section"] == it["section"]]
    elif args[1].isdigit():
        sec_items = [i for i in items if i["section"] == it["section"] and i["id"] != it["id"]]
        sec_items.insert(max(0, min(int(args[1]) - 1, len(sec_items))), it)
        for pos, i in enumerate(sec_items, 1):
            x("UPDATE fitems SET pos=? WHERE id=?", (pos, i["id"]))
    else:
        return await reply(update, "Give a position number, or a section: season, series, movie, extra.")
    await reply(update, f"✅ moved. /fshow F#{f['id']}")


@admin_only
async def cmd_fremove(update, ctx):
    f, args = _need_franchise(ctx, list(ctx.args or []))
    items = ordered_items(f) if f else []
    if not f or len(args) != 1 or not args[0].isdigit() or not 1 <= int(args[0]) <= len(items):
        return await reply(update, "Usage: /fremove F#3 <item number from /fshow>")
    it = items[int(args[0]) - 1]
    x("DELETE FROM fitems WHERE id=?", (it["id"],))
    await reply(update, f"🗑 removed “{item_name(it)}” from the franchise (the files and titles stay).")


@admin_only
async def cmd_frename(update, ctx):
    f, args = _need_franchise(ctx, list(ctx.args or []))
    if not f or not args:
        return await reply(update, "Usage: /frename F#3 New Name")
    x("UPDATE franchises SET name=? WHERE id=?", (" ".join(args).strip("\"'")[:120], f["id"]))
    await reply(update, f"✏️ F#{f['id']} is now “{' '.join(args)[:120]}”.")


@admin_only
async def cmd_fkind(update, ctx):
    f, args = _need_franchise(ctx, list(ctx.args or []))
    if not f or len(args) != 1 or args[0].lower() not in ("movie", "cartoon"):
        return await reply(update, "Usage: /fkind F#3 cartoon|movie   (moves it between the two sections)")
    x("UPDATE franchises SET kind=? WHERE id=?", (args[0].lower(), f["id"]))
    await reply(update, f"{F_ICON[args[0].lower()]} “{f['name']}” is now a {args[0].lower()} franchise.")


@admin_only
async def cmd_fdelete(update, ctx):
    f, args = _need_franchise(ctx, list(ctx.args or []))
    if not f:
        return await reply(update, "Usage: /fdelete F#3 confirm")
    if not args or args[0].lower() != "confirm":
        return await reply(update, f"Delete “{f['name']}” (only the grouping goes)? Send /fdelete F#{f['id']} confirm")
    x("DELETE FROM fitems WHERE fid=?", (f["id"],))
    x("DELETE FROM franchises WHERE id=?", (f["id"],))
    await reply(update, "🗑 Franchise deleted.")


@admin_only
async def cmd_cartoon(update, ctx):
    """/cartoon *250 *251 on|off  - move series/movies into the Cartoons section (out of the normal A-Z lists) and back"""
    args = list(ctx.args or [])
    if not args or args[-1].lower() not in ("on", "off"):
        return await reply(update, "Usage: /cartoon *250 *251 on     (move to Cartoons)\n       /cartoon *250 off          (back to the normal lists)\n"
                                   "       /cartoon on|off            (the title you have open)")
    flag = 1 if args.pop().lower() == "on" else 0
    ts = [title_by_ref(a) for a in args if REF_RE.match(a)] or [title_by_id(ctx.user_data.get("cur_title"))]
    ts = [t for t in ts if t]
    if not ts:
        return await reply(update, "I could not find that title.")
    for i in range(0, len(ts), 500):
        x(f"UPDATE titles SET cartoon=? WHERE id IN ({ids_in([t['id'] for t in ts[i:i + 500]])})", (flag,))
    invalidate()
    await reply(update, f"{'🎨' if flag else '📺'} {len(ts)} title(s) moved {'to Cartoons' if flag else 'back to the normal lists'}.")


def search_franchises(query, kind=None, uid=None):
    """franchises whose name matches the search words (small list, so a simple scan): [{'_f': row}, ...] best first.
    'm:' searches only movie franchises, 's:' only cartoon franchises."""
    qn = norm(query)
    if not qn:
        return []
    qt, on, out = qn.split(), (nsfw_on(uid) if uid else False), []
    for f in q("SELECT f.*, (SELECT COUNT(*) FROM fitems i WHERE i.fid=f.id) n FROM franchises f"):
        if (f["nsfw"] and not on) or (kind == "movie" and f["kind"] != "movie") or (kind == "series" and f["kind"] != "cartoon"):
            continue
        nk = norm(f["name"])
        toks = nk.split()
        full = all(any(t.startswith(w) for t in toks) for w in qt)
        score = 100 if nk == qn else 90 if nk.startswith(qn) else 80 if full else fuzz.WRatio(qn, nk)
        if full or score >= 86:
            out.append((score, nk, {"_f": f}))
    out.sort(key=lambda r: (-r[0], r[1]))
    return [r[2] for r in out]


def _in_library(credits):
    """Return matching library titles as (media, tmdb_id, name, year, order, title_id)."""
    out = []
    for media, tmdb_id, name, year, order in credits:
        kind = "series" if media == "tv" else "movie"
        r = q("SELECT t.id, t.name FROM titles t JOIN tmeta m ON m.title_id=t.id "
              "WHERE m.tmdb_id=? AND m.media=? AND t.kind=? "
              "AND EXISTS (SELECT 1 FROM files f WHERE f.title_id=t.id AND f.deleted=0) LIMIT 1",
              (tmdb_id, media, kind))
        if r:
            out.append((media, tmdb_id, r[0]["name"], year, order, r[0]["id"]))
    return out


async def get_person(name):
    """Cached lookup: the best person match for a name, with the main-cast credits."""
    key = norm(name)
    hit = q("SELECT * FROM person WHERE name=? COLLATE NOCASE", (name,))
    if hit and time.time() - hit[0]["fetched"] < 90 * 86400:
        return hit[0]
    found = await TM.person_search(name)
    if not found:
        return None
    best = next((p for p in found if norm(p["name"]) == key), found[0])
    creds = await TM.person_credits(best["id"])
    creds = sorted(creds, key=lambda c: c[4])[:40]
    x("INSERT OR REPLACE INTO person(id,name,tmdb_pid,credits,fetched,photo) VALUES(?,?,?,?,?,?)",
      (best["id"], best["name"], best["id"], json.dumps([list(c) for c in creds]), int(time.time()),
       best.get("profile")))
    return q("SELECT * FROM person WHERE id=?", (best["id"],))[0]


# ===================================================================== boot
async def post_init(app):
    try:
        changed = sync_data()
        log.info("catalogue %s", "imported" if changed else "up to date")
    except ImportError:
        log.error("data.py not found - run grouper.py first")
    try:
        sync_tmdb_meta()
    except Exception as e:                                   # noqa
        log.warning("tmdb_meta.jsonl not imported: %s", e)
    if STORAGE_CHANNEL:
        CHANNELS.setdefault(STORAGE_CHANNEL, "Bot uploads")
    assign_numbers()
    all_titles()
    app.create_task(autodel_worker(app))
    app.create_task(tmdb_worker(app))
    await app.bot.set_my_commands([
        BotCommand("start", "Main menu"), BotCommand("help", "Help"), BotCommand("manual", "Get files by number"),
        BotCommand("watched", "Mark watched"), BotCommand("unwatched", "Mark unwatched"),
        BotCommand("stats", "Statistics"), BotCommand("stop", "Stop sending"), BotCommand("about", "About / credits")])


async def on_error(update, ctx):
    err = ctx.error
    if isinstance(err, (NetworkError, TimedOut, httpx.HTTPError)):
        log.warning("Telegram network glitch (%s: %s), retrying...", type(err).__name__, err)
        return
    log.error("Unhandled exception:", exc_info=err)


def main():
    try:                                                   # optional: a faster event loop (pip install uvloop)
        import uvloop
        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
    except ImportError:
        pass
    if not TOKEN or not ADMINS:
        raise SystemExit("Set BOT_TOKEN and ADMIN_IDS in .env")
    app = Application.builder().token(TOKEN).concurrent_updates(CONCURRENCY).connection_pool_size(CONCURRENCY).post_init(post_init).build()
    app.add_error_handler(on_error)
    app.add_handler(TypeHandler(Update, gate), group=-1)
    for name, fn in [("start", cmd_start), ("help", cmd_help), ("manual", cmd_manual), ("watched", cmd_watched),
                     ("unwatched", cmd_unwatched), ("stop", cmd_stop), ("stats", cmd_stats),
                     ("delete", cmd_delete), ("restore", cmd_restore), ("rename", cmd_rename),
                     ("lockseries", cmd_lock), ("unlockseries", cmd_unlock), ("dedupe", cmd_dedupe),
                     ("broadcast", cmd_broadcast), ("reload", cmd_reload), ("users", cmd_users),
                     ("ban", cmd_ban), ("unban", cmd_unban), ("broken", cmd_broken),
                     ("series", cmd_series), ("collection", cmd_collection), ("movie", cmd_movie), ("addto", cmd_addto),
                     ("merge", cmd_merge), ("ungroup", cmd_ungroup), ("info", cmd_info),
                     ("needsnaming", cmd_needsnaming), ("unnamed", cmd_unnamed), ("target", cmd_target), ("namelast", cmd_namelast),
                     ("nsfw", cmd_nsfw), ("nsfwscan", cmd_nsfwscan), ("nsfwpass", cmd_nsfwpass), ("nsfwlist", cmd_nsfwlist),
                     ("tmdbstatus", cmd_tmdbstatus), ("tmdbsync", cmd_tmdbsync), ("tmdbfix", cmd_tmdbfix),
                     ("autodelete", cmd_autodelete), ("about", cmd_about),
                     ("setposter", cmd_setposter), ("setinfo", cmd_setinfo), ("fixnumbers", cmd_fixnumbers),
                     ("export", cmd_export), ("franchise", cmd_franchise), ("fadd", cmd_fadd), ("fshow", cmd_fshow), ("fmove", cmd_fmove),
                     ("fremove", cmd_fremove), ("frename", cmd_frename), ("fkind", cmd_fkind), ("fdelete", cmd_fdelete),
                     ("cartoon", cmd_cartoon)]:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(MessageHandler(filters.UpdateType.CHANNEL_POST, on_channel_post))
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & ~filters.COMMAND, on_message))
    log.info("bot starting")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()