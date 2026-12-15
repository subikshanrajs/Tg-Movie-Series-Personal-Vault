#!/usr/bin/env python3
"""
tmdb_local.py - run on YOUR machine (not the VM).

Matches every series/movie in data.py with TMDB and writes tmdb_meta.jsonl (posters, plots, ratings, genres).
Upload that file next to bot.py; the bot imports it on start and on /reload, so the VM never has to talk to TMDB.

  python tmdb_local.py                  # first run ~20-40 min; later runs only look up NEW titles
  python tmdb_local.py --retry-none     # try the titles that had no match again
  python tmdb_local.py --rps 8          # faster (be polite)

Needs TMDB_API_KEY (or TMDB_TOKEN) in .env. Progress is saved in tmdb_cache.json, so Ctrl+C and re-run is safe.
"""
import argparse
import ast
import asyncio
import json
import os
import sys
import time

from dotenv import load_dotenv

from common import NSFW_RE
from tmdb import TMDB, NOTICE


def read_titles(path):
    """(id, kind, name, year) for every title in data.py, streamed"""
    on = False
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("TITLES = ["):
                on = True
            elif line.startswith("]"):
                on = False
            elif on and line.strip():
                yield ast.literal_eval(line.strip().rstrip(","))


def wanted(kind, name):
    return kind in ("series", "movie") and not NSFW_RE.search(name) \
        and not name.startswith("Needs naming") and not name.startswith("\u26a0")


def load_cache(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_cache(path, cache):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, path)


async def run(args, tm):
    cache = load_cache(args.cache)
    titles = [t for t in read_titles(args.data) if wanted(t[1], t[2])]
    todo = []
    for tid, kind, name, year in titles:
        key = f"{kind}|{name}|{year}"
        c = cache.get(key)
        if c is None or (args.retry_none and c["r"] is None):
            todo.append((key, kind, name, year))
    print(f"{len(titles)} titles in data.py, {len(todo)} to look up ({len(titles) - len(todo)} already cached)")
    if todo:
        await tm.load_genres()
    delay, done, fails = 1.0 / max(args.rps, 0.5), 0, 0
    for key, kind, name, year in todo:
        for attempt in range(3):
            try:
                res = await tm.match("tv" if kind == "series" else "movie", name, year)
                cache[key] = {"r": res, "t": int(time.time())}
                break
            except Exception as e:                           # noqa
                if attempt == 2:
                    fails += 1
                    print(f"  ! {name}: {e}")
                await asyncio.sleep(3)
        done += 1
        if done % 100 == 0:
            save_cache(args.cache, cache)
            print(f"  {done}/{len(todo)} looked up")
        await asyncio.sleep(delay)
    save_cache(args.cache, cache)

    ok = none = 0
    unmatched = []
    with open(args.out, "w", encoding="utf-8") as out:
        out.write(json.dumps({"generated": int(time.time()), "notice": NOTICE}) + "\n")
        for tid, kind, name, year in titles:
            c = cache.get(f"{kind}|{name}|{year}")
            if c is None:
                continue
            if c["r"]:
                out.write(json.dumps({"id": tid, "status": "ok", **c["r"]}, ensure_ascii=False) + "\n")
                ok += 1
            else:
                out.write(json.dumps({"id": tid, "status": "none"}) + "\n")
                none += 1
                unmatched.append(f"T#{tid}\t{kind}\t{name}")
    with open("tmdb_unmatched.txt", "w", encoding="utf-8") as f:
        f.write("\n".join(unmatched) + "\n")
    print(f"\nwrote {args.out}: {ok} matched, {none} without a match (list in tmdb_unmatched.txt), {fails} failed lookups")
    print("upload tmdb_meta.jsonl to the VM, then send /reload to the bot (or restart it).")


def main():
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", default="data.py")
    ap.add_argument("--out", default="tmdb_meta.jsonl")
    ap.add_argument("--cache", default="tmdb_cache.json")
    ap.add_argument("--rps", type=float, default=6)
    ap.add_argument("--retry-none", action="store_true")
    args = ap.parse_args()
    tm = TMDB(os.getenv("TMDB_API_KEY", ""), os.getenv("TMDB_TOKEN", ""))
    if not tm.enabled:
        sys.exit("Put TMDB_API_KEY=... (or TMDB_TOKEN=...) in .env first")
    asyncio.run(run(args, tm))


if __name__ == "__main__":
    main()