#!/usr/bin/env python3
"""
grouper.py - run this on your LOCAL machine.

  python grouper.py channel1.json                 # first channel
  python grouper.py channel2.json                 # later: adds channel 2, numbering CONTINUES
  python grouper.py channel1.json channel2.json   # or several at once

Input : Telegram Desktop -> channel -> Export chat history -> format JSON (media NOT required)
Output: data.py        (give this to the bot)
        library.json   (KEEP THIS: remembers file numbers + title ids so they never change)
        unparsed.txt   (file names the parser could not understand - review / fix common.py)

Manual grouping (saved in groups.txt, applied on every run - edit that file freely):
  python grouper.py --series 30783-30900 "Boruto" --season 1      # nameless numbered files -> a series
  python grouper.py --collection 300-310 "Harry Potter Collection" # different movies -> one collection
  python grouper.py --movie 500-501 "Inception (2010)"             # several qualities of ONE movie
  python grouper.py --add 57 45300-45305 [--season 2]              # put more files into title number 57
  add --priority to any of these (or write "collection!" in groups.txt) and that rule wins overlaps
Title numbers (T#57) and their file ranges are listed in titles.txt after every run.
suspects.txt lists runs of consecutively numbered files (001, 002, 003 ...) that look like series.

Options:
  --reparse      re-parse every stored file name (use after improving common.py)
  --fuzzy 92     similarity % for merging slightly different series spellings (100 = off)
  --min-size-mb  ignore videos smaller than this (samples/trailers)
  --chat-id      override the channel id if the export has a wrong/missing one
"""
import argparse
import json
import os
import pprint
import re
import sys
import time
from collections import Counter, defaultdict

from rapidfuzz import fuzz, process

from common import VIDEO_EXTS, lead_number, make_junk_re, norm, parse_name, title_key


# ------------------------------------------------------------------ reading exports
def flatten(t):
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return "".join(x if isinstance(x, str) else x.get("text", "") for x in t)
    return ""


_NOT_VIDEO_EXT = {".srt", ".ass", ".sub", ".idx", ".smi", ".pdf", ".epub", ".cbr", ".cbz", ".rar", ".zip", ".7z",
                  ".mobi", ".txt", ".jpg", ".png", ".apk", ".exe", ".iso", ".nfo", ".aac", ".mp3", ".flac", ".m4a"}


def is_video(m):
    if m.get("media_type") in ("animation", "video_message", "sticker", "voice_message", "audio_file"):
        return False
    name = (m.get("file_name") or m.get("file") or "").lower()
    mime = m.get("mime_type") or ""
    if m.get("media_type") == "video_file" or mime.startswith("video/") or name.endswith(VIDEO_EXTS + (".m4", ".szn")):
        return True
    # a big file with NO extension / a sponsor tag as extension (mime says 'zip' but it is a video)
    ext = os.path.splitext(name)[1]
    size = int(m.get("file_size") or 0)
    if size >= 50 * 1024 * 1024 and ext not in _NOT_VIDEO_EXT \
            and not re.fullmatch(r"\.(\d{2,5}|r\d\d|z\d\d|part\d+)", ext) \
            and not re.search(r"\.(zip|rar|7z|tar|gz)\.", name):
        return ext == "" or ext.startswith(".@") or len(ext) > 8 or not ext[1:].isalnum()
    return False


def file_name_of(m):
    n = m.get("file_name")
    if not n:
        f = m.get("file") or ""
        if f and not f.startswith("("):
            n = os.path.basename(f)
    return n or ""


def iter_chats(data):
    if "messages" in data:
        yield data
    elif isinstance(data.get("chats"), dict):
        for c in data["chats"].get("list", []):
            if "messages" in c:
                yield c


def chat_id_of(chat):
    cid = int(chat.get("id", 0))
    ctype = chat.get("type", "")
    if cid >= 10 ** 12:                       # already has the 100 prefix
        return -cid
    if "channel" in ctype or "supergroup" in ctype:
        return int(f"-100{cid}")
    if "group" in ctype:
        return -cid
    return cid


# ------------------------------------------------------------------ state
def load_state(path):
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    return {"version": 1, "next_num": 1, "next_title_id": 1,
            "channels": {}, "index": {}, "records": {}, "title_ids": {}}


def save_state(path, state):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, separators=(",", ":"))
    if os.path.exists(path):
        os.replace(path, path + ".bak")
    os.replace(tmp, path)


def ingest(state, path, args):
    print(f"reading {path} ...")
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    chats = list(iter_chats(data))
    if not chats:
        sys.exit(f"{path}: no chat with messages found")
    if args.chat_id and len(chats) != 1:
        sys.exit("--chat-id can only be used when the export holds exactly one chat")
    for chat in chats:
        cid = args.chat_id or chat_id_of(chat)
        name = args.name or chat.get("name") or str(cid)
        msgs = sorted((m for m in chat["messages"] if m.get("type", "message") == "message"),
                      key=lambda m: m["id"])
        new = 0
        for m in msgs:
            if not is_video(m):
                continue
            size = int(m.get("file_size") or 0)
            if size and size < args.min_size_mb * 1024 * 1024:
                continue
            k = f"{cid}:{m['id']}"
            if k in state["index"]:
                continue
            cap = flatten(m.get("text")).strip().split("\n")[0][:200]
            num = state["next_num"]
            state["next_num"] += 1
            state["index"][k] = num
            state["records"][str(num)] = {
                "chat_id": cid, "msg_id": m["id"], "name": file_name_of(m) or cap,
                "size": size, "date": int(m.get("date_unixtime") or 0)}
            new += 1
        if new or str(cid) not in state["channels"]:
            state["channels"][str(cid)] = name
        print(f"  channel '{name}' (chat_id {cid}): {new} new files -> numbers up to {state['next_num'] - 1}")


# ------------------------------------------------------------------ sponsors / manual rules
_CLEAN_HANDLE = re.compile(r"[@\uff20](\w+)(?=[\s.\[\](){}\-,;:!]|$)")


def collect_junk(records, strip_file):
    """-> (junk regex, known sponsor handles).
    Handles seen cleanly ('@Doraemon_Tamil Episode 1') are struck out as a whole; names glued to a handle
    with underscores keep their title. strip.txt (one word per line) adds more words to remove."""
    handles = set()
    for r in records.values():
        for h in _CLEAN_HANDLE.findall(r.get("name", "")):
            if len(h) >= 3 and h.count("_") <= 2:
                handles.add(h.lower())
    extra = []
    if os.path.exists(strip_file):
        with open(strip_file, encoding="utf-8") as f:
            extra = [l.strip().lower() for l in f if l.strip() and not l.startswith("#")]
    return make_junk_re(extra), handles


def parse_ranges(txt):
    """'300-310,315,#320-322' -> [300..310, 315, 320..322]"""
    out = []
    for part in re.split(r"[,\s]+", txt.strip()):
        if not part:
            continue
        m = re.fullmatch(r"#?(\d+)(?:-#?(\d+))?", part)
        if not m:
            raise ValueError(f"bad range '{part}'")
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out.extend(range(min(a, b), max(a, b) + 1))
    return out


def load_rules(path):
    rules = []
    if not os.path.exists(path):
        return rules
    with open(path, encoding="utf-8") as f:
        for ln, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = re.match(r"^(series|collection|movie|add)(!?)\s+(\S+)\s+(.+)$", line, re.I)
            if not m:
                print(f"  ! {path} line {ln}: can't read '{line}'")
                continue
            typ, prio, first, rest = m.group(1).lower(), bool(m.group(2)), m.group(3), m.group(4).strip()
            season = None
            sm = re.search(r"\bseason=(\d+)\b", rest, re.I)
            if sm:
                season = int(sm.group(1))
                rest = (rest[:sm.start()] + rest[sm.end():]).strip()
            try:
                if typ == "add":
                    rules.append({"type": "add", "tid": int(first.lstrip("tT#")), "nums": parse_ranges(rest),
                                  "season": season, "line": ln, "prio": prio})
                else:
                    name = rest.strip().strip('"').strip("'").strip()
                    rules.append({"type": typ, "name": name, "nums": parse_ranges(first),
                                  "season": season, "line": ln, "prio": prio})
            except ValueError as e:
                print(f"  ! {path} line {ln}: {e}")
    return rules


def append_rule(path, line):
    with open(path, "a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(f"  + saved to {path}: {line}")


def hint(w):
    """a number that looks like an episode index for a file that has no series name"""
    if w["kind"] == "series" and w["title"] == "Unknown":
        return w["episode"] or None
    if w["kind"] == "movie":
        return lead_number(w["name"])
    return None


UNNAMED = "\u26a0 Unnamed files (rename me)"
_TG_DEFAULT = re.compile(r"^(?:video|document|file|vid|img|photo|animation)[ _\-\d.:]*$|^\d{6,}[ _\-\d.]*$", re.I)
_NUM_TAIL = re.compile(r"^(?P<stem>.*?[^\W\d_].*?)[\s\-\u2013:,(]*(?:(?:part|pt|vol|volume|ep|episode|episodio|capitulo|cap)[\s.]*)?"
                       r"(?P<n>\d{1,3})\)?\s*$", re.I)
_LETTERS = re.compile(r"[^A-Za-z\u0600-\u06FF\u0900-\u0dff]")


def is_unnamed(w):
    if w["title"] == "Unknown":
        return True
    if _TG_DEFAULT.match(os.path.splitext(w["name"])[0].strip()):
        return True
    return w["kind"] == "movie" and not w.get("year") and len(_LETTERS.sub("", w["title"])) < 3


def stem_series(work, covered, min_items=4):
    """'Death Note - 01', 'The Story of O 02', 'Baddies 6' ... : year-less 'movies' that share a stem and
    differ only by a trailing number are episodes of one show."""
    groups = defaultdict(list)
    for n, w in work.items():
        if n in covered or w["kind"] != "movie" or w.get("year") or w.get("force_key") or w.get("force_id"):
            continue
        m = _NUM_TAIL.match(w["title"])
        if not m:
            continue
        stem = m.group("stem").strip(" -\u2013:,")
        if len(_LETTERS.sub("", stem)) < 4:
            continue
        groups[title_key(stem)].append((n, stem, int(m.group("n"))))
    notes = []
    for items in groups.values():
        if len(items) >= min_items and len({k for _, _, k in items}) >= min_items:
            stem = Counter(s for _, s, _ in items).most_common(1)[0][0]
            for n, _, k in items:
                work[n].update(kind="series", title=stem, season=1, episode=k, episode_end=None)
            notes.append(f"numbered stem -> series '{stem}': {len(items)} files (check titles.txt)")
    return notes


def build_work(state, rules, auto, min_run):
    """working copy of the records with manual rules + suspect-run buckets applied
    (library.json itself is never altered, so removing a rule restores the old grouping)."""
    work = {n: dict(r) for n, r in state["records"].items()}
    id_key = {v: k for k, v in state["title_ids"].items()}
    covered, notes = set(), []

    # rules marked with ! (e.g. "collection! 100-200 ...") are applied LAST, so they always win an overlap
    for rule in sorted(rules, key=lambda r: bool(r.get("prio"))):
        nums = [n for n in sorted(set(rule["nums"])) if str(n) in work]
        if not nums:
            notes.append(f"groups.txt line {rule['line']}: no files with those numbers")
            continue
        typ = rule["type"]
        if typ == "add":
            key = id_key.get(rule["tid"])
            if not key:
                notes.append(f"groups.txt line {rule['line']}: title number {rule['tid']} does not exist")
                continue
            kind = key.split(":", 1)[0]
        else:
            kind = typ
        pm = parse_name(rule["name"]) if typ == "movie" else None
        for i, n in enumerate(nums, 1):
            w = work[str(n)]
            if kind == "series":
                has_ep = w["kind"] == "series" and w.get("episode") is not None
                season = rule["season"] if rule.get("season") is not None else (
                    w["season"] if w["kind"] == "series" and w.get("season") is not None else 1)
                w.update(kind="series", season=season,
                         episode=w["episode"] if has_ep else (lead_number(w["name"]) or i),
                         episode_end=w["episode_end"] if has_ep else None)
            else:
                w.update(kind=kind, season=None, episode=None, episode_end=None)
            if typ == "add":
                w["force_id"] = rule["tid"]
            elif typ == "series":
                w.update(title=rule["name"], force_key="series:" + title_key(rule["name"]))
            elif typ == "collection":
                w.update(title=rule["name"], year=None, force_key="collection:" + title_key(rule["name"]))
            else:
                w.update(title=pm["title"], year=pm["year"],
                         force_key=f"movie:{title_key(pm['title'])}-{pm['year'] or ''}")
            covered.add(str(n))

    # ---- suspect runs: consecutive files whose names start 001, 002, 003 (or have only S01E0x and no name)
    suspects, run = [], []

    def flush():
        if len({h for _, h in run}) >= min_run:
            first, last = run[0][0], run[-1][0]
            suspects.append({"first": int(first), "last": int(last), "items": list(run)})
            if auto:
                for n, h in run:
                    w = work[n]
                    w.update(kind="series", title=f"Needs naming {first}-{last}", episode=h, episode_end=None,
                             season=w["season"] if w["season"] is not None and w["title"] == "Unknown" else 1,
                             force_key=f"series:needsnaming{first}")
        run.clear()

    for n in sorted(work, key=int):
        h = None if n in covered else hint(work[n])
        if h is None:
            flush()
            continue
        if run and int(n) == int(run[-1][0]) + 1 and h in (run[-1][1], run[-1][1] + 1):
            run.append((n, h))
        else:
            flush()
            run.append((n, h))
    flush()
    notes += stem_series(work, covered)
    for n, w in work.items():                       # nothing useful to group by -> one clearly marked bucket
        if n not in covered and not w.get("force_key") and is_unnamed(w):
            w.update(kind="collection", title=UNNAMED, year=None, season=None, episode=None, episode_end=None,
                     force_key="collection:unnamed")
    return work, suspects, notes


# ------------------------------------------------------------------ grouping
def digits(s):
    return "".join(c if c.isdigit() else " " for c in s).split()


def _slots(work, nums):
    return {(work[n]["season"], work[n]["episode"]) for n in nums if work[n]["season"] is not None}


def _overlap(a, b):
    return len(a & b) / max(1, min(len(a), len(b)))


def refine_keys(state, work, file_title):
    """Decide, from the season/episode numbers, whether name variants are one show or two:
       * 'The X' vs 'X' that fill the SAME episode slots are different shows (Batman / The Batman) -> split
       * 'X 2009' vs 'X' that fill DIFFERENT slots are one show -> merge; overlapping ones (reboots) stay apart"""
    title_ids, report = state["title_ids"], []
    forced = lambda n: work[n].get("force_key") or work[n].get("force_id")
    by_key = defaultdict(list)
    for n, k in file_title.items():
        by_key[k].append(n)

    for key, nums in list(by_key.items()):
        if not key.startswith("series:") or len(nums) < 10:
            continue
        the = [n for n in nums if not forced(n) and work[n]["title"].lower().startswith("the ")]
        no = [n for n in nums if not forced(n) and n not in set(the)]
        if len(the) >= 5 and len(no) >= 5:
            ov = _overlap(_slots(work, the), _slots(work, no))
            if ov >= 0.5:
                new = key + "|the"
                for n in the:
                    file_title[n] = new
                by_key[new] = the
                by_key[key] = [n for n in nums if n not in set(the)]
                report.append(f"SPLIT  {key}: 'The ...' ({len(the)} files) kept apart from the rest ({len(no)}) - "
                              f"{ov:.0%} of their episode numbers collide")

    for key in sorted(k for k in by_key if k.startswith("series:")):
        m = re.fullmatch(r"series:(.+?)((?:19\d\d|20[0-2]\d))", key)
        base = "series:" + m.group(1) if m else None
        if not base or base not in by_key or not by_key[key]:
            continue
        ov = _overlap(_slots(work, by_key[key]), _slots(work, by_key[base]))
        label = f"{key} ({len(by_key[key])} files) vs {base} ({len(by_key[base])} files), overlap {ov:.0%}"
        if ov <= 0.2:
            for n in by_key[key]:
                file_title[n] = base
                work[n]["title"] = re.sub(r"[\s,(\-]*\(?(?:19|20)\d\d\)?\s*$", "", work[n]["title"]).strip() or work[n]["title"]
            by_key[base] = by_key[base] + by_key[key]
            by_key[key] = []
            report.append("MERGED " + label)
        else:
            report.append("KEPT   " + label + "  (same episodes in both = reboot or duplicate upload; merge by hand if it is one show)")
    return report


def group(state, work, fuzzy):
    title_ids = state["title_ids"]
    id_key = {v: k for k, v in title_ids.items()}
    saved_names = state.setdefault("title_names", {})
    free = {n: w for n, w in work.items() if not w.get("force_key") and not w.get("force_id")}

    # ---- series: canonical keys (stable across runs) + fuzzy merge of spelling variants
    counts = Counter(title_key(w["title"]) for w in free.values() if w["kind"] == "series")
    canon = [k.split(":", 1)[1] for k in title_ids
             if k.startswith("series:") and not k.startswith("series:needsnaming")]
    canon_set = set(canon)
    mapping = {}
    for k, _ in counts.most_common():
        if k in canon_set:
            mapping[k] = k
            continue
        best = None
        if canon and fuzzy < 100 and len(k) >= 7:
            res = process.extractOne(k, canon, scorer=fuzz.ratio, score_cutoff=fuzzy)
            if res and digits(res[0]) == digits(k):
                best = res[0]
        if best:
            mapping[k] = best
        else:
            canon.append(k)
            canon_set.add(k)
            mapping[k] = k

    # ---- movies: title + year (a year-less copy joins the only known year)
    years = defaultdict(set)
    for w in free.values():
        if w["kind"] == "movie" and w["year"]:
            years[title_key(w["title"])].add(w["year"])

    def movie_key(w):
        base = title_key(w["title"])
        y = w["year"] or (next(iter(years[base])) if len(years[base]) == 1 else "")
        return f"movie:{base}-{y}"

    file_title = {}
    for n, w in work.items():
        if w.get("force_id"):
            key = id_key[w["force_id"]]
        elif w.get("force_key"):
            key = w["force_key"]
        elif w["kind"] == "series":
            key = "series:" + mapping[title_key(w["title"])]
        else:
            key = movie_key(w)
        file_title[n] = key
    report = refine_keys(state, work, file_title)
    for key in set(file_title.values()):
        if key not in title_ids:
            title_ids[key] = state["next_title_id"]
            state["next_title_id"] += 1

    names, yrs = defaultdict(Counter), defaultdict(Counter)
    for n, w in work.items():
        if not w.get("force_id"):
            names[file_title[n]][w["title"]] += 1
            if w.get("year"):
                yrs[file_title[n]][w["year"]] += 1

    titles = []
    for key in sorted(set(file_title.values()), key=lambda k: title_ids[k]):
        if names[key]:
            name = names[key].most_common(1)[0][0]
            saved_names[key] = name
        else:
            name = saved_names.get(key, key)
        year = yrs[key].most_common(1)[0][0] if yrs[key] else None
        titles.append((title_ids[key], key.split(":", 1)[0], name, year))

    files = []
    for n in sorted(work, key=int):
        w = work[n]
        files.append((int(n), title_ids[file_title[n]], w["season"], w["episode"], w["episode_end"],
                      w["chat_id"], w["msg_id"], w["size"], w["quality"], w["lang"], w["name"], w["date"]))
    return titles, files, report


def write_data(path, channels, titles, files):
    with open(path, "w", encoding="utf-8") as f:
        f.write("# AUTO-GENERATED by grouper.py -- do not edit by hand\n")
        f.write(f"GENERATED = {int(time.time())}\n\n")
        f.write("# chat_id -> channel name\nCHANNELS = " +
                pprint.pformat({int(k): v for k, v in channels.items()}, width=120, sort_dicts=False) + "\n\n")
        f.write("# (id, kind, name, year)\nTITLES = [\n")
        for t in titles:
            f.write(f"    {t!r},\n")
        f.write("]\n\n# (num, title_id, season, episode, episode_end, chat_id, msg_id, size, quality, lang, orig_name, date)\nFILES = [\n")
        for t in files:
            f.write(f"    {t!r},\n")
        f.write("]\n")


def write_titles_txt(path, titles, files):
    span = defaultdict(list)
    for f in files:
        span[f[1]].append(f[0])
    with open(path, "w", encoding="utf-8") as out:
        out.write("# T#  kind  files  file-number range  name      (use T# with --add, or type T#57 in the bot)\n")
        for tid, kind, name, year in sorted(titles, key=lambda t: t[0]):
            nums = span[tid]
            out.write(f"T#{tid:<6} {kind:<10} {len(nums):>5}  #{min(nums)}-#{max(nums)}  {name}"
                      f"{f' ({year})' if year and kind == 'movie' else ''}\n")


def write_suspects(path, suspects, work, channels, auto):
    with open(path, "w", encoding="utf-8") as out:
        out.write("SUSPECT SERIES - runs of consecutive files whose names start 001, 002, 003 ...\n")
        if auto:
            out.write('Until you name them they sit in placeholder series called "Needs naming A-B" in the bot.\n')
        out.write("Name one with:  python grouper.py --series FIRST-LAST \"Series Name\" [--season N]\n\n")
        for i, s in enumerate(suspects, 1):
            items = s["items"]
            ch = channels.get(str(work[items[0][0]]["chat_id"]), "?")
            out.write(f"#{i}  files {s['first']}-{s['last']}  ({len(items)} files, numbers {items[0][1]} -> {items[-1][1]})  channel: {ch}\n")
            show = items if len(items) <= 6 else items[:3] + [None] + items[-2:]
            for it in show:
                out.write("      ...\n" if it is None else f"      {it[0]:>7}  {work[it[0]]['name']}\n")
            out.write(f'      -> python grouper.py --series {s["first"]}-{s["last"]} "Series Name"\n\n')


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("exports", nargs="*", help="Telegram JSON export file(s)")
    ap.add_argument("--state", default="library.json")
    ap.add_argument("--out", default="data.py")
    ap.add_argument("--groups", default="groups.txt", help="manual grouping rules")
    ap.add_argument("--strip-file", default="strip.txt", help="extra sponsor words to remove, one per line")
    ap.add_argument("--fuzzy", type=int, default=92)
    ap.add_argument("--min-size-mb", type=float, default=0)
    ap.add_argument("--min-run", type=int, default=3, help="min consecutive numbered files to call it a suspect series")
    ap.add_argument("--no-auto-suspects", action="store_true", help="only list suspects, do not bucket them")
    ap.add_argument("--chat-id", type=int)
    ap.add_argument("--name", help="channel display name (single chat only)")
    ap.add_argument("--reparse", action="store_true")
    ap.add_argument("--series", nargs=2, action="append", metavar=("RANGE", "NAME"))
    ap.add_argument("--collection", nargs=2, action="append", metavar=("RANGE", "NAME"))
    ap.add_argument("--movie", nargs=2, action="append", metavar=("RANGE", "NAME"))
    ap.add_argument("--add", nargs=2, action="append", metavar=("TITLE_NO", "RANGE"))
    ap.add_argument("--season", type=int, help="season for --series / --add")
    ap.add_argument("--priority", action="store_true",
                    help="the rule being added wins over every other rule that touches the same files")
    args = ap.parse_args()

    for typ in ("series", "collection", "movie"):
        for rng, name in getattr(args, typ) or []:
            parse_ranges(rng)
            append_rule(args.groups, f'{typ}{"!" if args.priority else ""} {rng} "{name}"' + (f" season={args.season}" if typ == "series" and args.season else ""))
    for tid, rng in args.add or []:
        parse_ranges(rng)
        append_rule(args.groups, f"add {tid.lstrip('tT#')} {rng}" + (f" season={args.season}" if args.season else ""))

    state = load_state(args.state)
    for p in args.exports:
        ingest(state, p, args)
    if not state["records"]:
        sys.exit("nothing to do - give me at least one export file")

    junk, handles = collect_junk(state["records"], args.strip_file)
    print("parsing file names ...")
    for r in state["records"].values():
        if args.reparse or "kind" not in r:
            r.update(parse_name(r["name"], junk=junk, handles=handles))

    rules = load_rules(args.groups)
    print(f"grouping ... ({len(rules)} manual rule(s))")
    work, suspects, notes = build_work(state, rules, not args.no_auto_suspects, args.min_run)
    titles, files, report = group(state, work, args.fuzzy)
    with open("variants.txt", "w", encoding="utf-8") as vf:
        vf.write("Name-variant decisions (year suffix / 'The' prefix)\n\n" + "\n".join(report) + "\n")
    write_data(args.out, state["channels"], titles, files)
    write_titles_txt("titles.txt", titles, files)
    write_suspects("suspects.txt", suspects, work, state["channels"], not args.no_auto_suspects)
    save_state(args.state, state)
    for n in notes:
        print("  !", n)

    bad = [(n, r["name"]) for n, r in state["records"].items()
           if r["title"] == "Unknown" or len(norm(r["title"])) < 2]
    with open("unparsed.txt", "w", encoding="utf-8") as f:
        for n, name in bad:
            f.write(f"{n}\t{name}\n")

    series_ids = {t[0] for t in titles if t[1] == "series"}
    eps = {(f[1], f[2], f[3]) for f in files if f[1] in series_ids}
    print("\n=== done ===")
    print(f"files      : {len(files)}   channels: {len(state['channels'])}")
    print(f"series     : {len(series_ids)} ({len(eps)} episodes)   "
          f"movies: {sum(1 for t in titles if t[1] == 'movie')}   collections: {sum(1 for t in titles if t[1] == 'collection')}")
    print(f"suspects   : {len(suspects)} numbered runs (see suspects.txt)")
    print(f"unparsed   : {len(bad)} (see unparsed.txt)      title numbers: titles.txt      variants: variants.txt")
    print(f"wrote {args.out} and {args.state}  - keep {args.state} and {args.groups} for the next run!")


if __name__ == "__main__":
    main()