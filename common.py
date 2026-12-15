"""common.py - filename parsing + text normalisation shared by grouper.py and bot.py"""
import re
import unicodedata
from urllib.parse import unquote

VIDEO_EXTS = (".mkv", ".mp4", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v", ".ts", ".mpg", ".mpeg",
              ".3gp", ".m2ts", ".rmvb", ".divx", ".vob", ".mts")
_STRIP_EXTS = VIDEO_EXTS + (".m4", ".szn")          # truncated / odd extensions seen in the channel

QUALITY_RANK = {"2160p": 6, "1440p": 5, "1080p": 4, "720p": 3,
                "576p": 2, "480p": 2, "360p": 1, "240p": 0}

# ----------------------------------------------------------------- normalising
_SEP = re.compile(r"[^\w\u0900-\u0dff]+")          # keeps Indic scripts intact


def strip_accents(s: str) -> str:
    out = []
    for c in unicodedata.normalize("NFKD", s):
        if unicodedata.combining(c) and out and ord(out[-1]) < 0x250:
            continue                                  # only strip Latin accents
        out.append(c)
    return "".join(out)


def norm(s: str) -> str:
    """lower-case, accent-free, punctuation-free, single-spaced."""
    s = strip_accents(s or "").lower().replace("&", " and ").replace("_", " ")
    s = re.sub(r"['\u2019`]", "", s)
    return _SEP.sub(" ", s).strip()


def title_key(s: str) -> str:
    """compact key used to group files of the same title."""
    n = norm(s)
    if n.startswith("the "):
        n = n[4:]
    return n.replace(" ", "")


def smart_title(s: str) -> str:
    if s and (s == s.lower() or s == s.upper()):
        return re.sub(r"[A-Za-z]+(?:'[A-Za-z]+)?", lambda m: m.group(0).capitalize(), s.lower())
    return s


# ----------------------------------------------------------------- NSFW keywords (names only; flag the rest by hand)
NSFW_RE = re.compile(r"\b(xxx|porn\w*|erotic\w*|playboy|penthouse|hentai|hardcore|softcore|milf|bdsm|fetish|nude|naked|"
                     r"nympho\w*|emmanuelle|emanuelle|18\+|adult parody|sex ?tape|sex ?files)\b", re.I)

# ----------------------------------------------------------------- junk (sponsors, sites, symbols)
_SYMS = re.compile("[\U0001F000-\U0001FAFF\u2190-\u21FF\u2300-\u23FF\u25A0-\u25FF\u2600-\u27BF\u2B00-\u2BFF"
                   "\u2122\u00A9\u00AE\u00AA\uFE0F\u200D]")

DEFAULT_JUNK = (
    "tnaflix", "tubepornclassic", "eporner", "toonsouthindia", "1tamilmv", "tamilmv", "1tamilblasters",
    "downloadfiilm", "watchomovies", "convert-video-online", "convert video online", "droidistik",
    "cuevana 3", "cuevana", "atomohd", "egybest", "faselhd pro", "faselhd", "cima4u", "vegamovies", "wiflix",
    "rarbg", "yts mx", "yts", "pahe", "galaxytv", "chv", "ystv", "vose", "vostfr", "hardsub",
    "ai upscaled", "watch erotic adult movies 18+", "watch erotic adult movies 18", "watch erotic adult movies", "online free",
    "google drive", "on telegram", "www", "xvideos", "wolfmax4k", "m-p4", "pegados4",
    "\u06a9\u0627\u0646\u0627\u0644 \u0641\u06cc\u0644\u0645\u0647", "\u06a9\u0627\u0646\u0627\u0644\u0645\u0648\u0646",
)
_TLD = r"(?:[ ._-]?(?:com|net|org|nl|to|me|in|tv|co|cc|info))?"


def make_junk_re(extra=()):
    """regex that strips sponsor/site words (built-in list + your strip.txt)."""
    words = {w.strip().lower() for w in list(DEFAULT_JUNK) + list(extra) if w and len(w.strip()) >= 2}
    words = sorted(words, key=len, reverse=True)
    return re.compile(r"(?<![a-z0-9])(?:%s)%s(?![a-z0-9])" % ("|".join(re.escape(w) for w in words), _TLD), re.I)


_DEFAULT_JUNK_RE = make_junk_re()
_HANDLE = re.compile(r"[@\uff20](\w+)")
_GENERIC_HANDLES = {"cc", "cc_all", "rarefilms", "hdrare", "adults_links"}


def _handle_sub(m, known):
    """@sponsor tags are struck out. A name glued to a handle with underscores
    ('@adultkiss_Lee_Anne_and_...') keeps its title."""
    tok = m.group(1)
    if tok.lower() in known:
        return " "
    if "_" in tok:
        parts = tok.split("_")
        if parts[0].lower() in known or tok.count("_") >= 3:
            k = 1
            while k < len(parts) - 1 and len("".join(parts[:k])) < 3:
                k += 1
            return " " + "_".join(parts[k:])
    return " "


# ----------------------------------------------------------------- patterns
_EXT_RE = re.compile(r"\.(?:%s)$" % "|".join(e[1:] for e in _STRIP_EXTS), re.I)
_HAS_LETTER = re.compile(r"[^\W\d_]")
_YEAR_PAREN = re.compile(r"\(\s*((?:19\d\d|20[01]\d|202[0-7]))\s*\)")
_YEAR_ANY = re.compile(r"(?<!\d)((?:19[2-9]\d|20[01]\d|202[0-7]))(?!\d)")
_QUALITY = re.compile(r"(?<![a-z0-9])(2160p|4k|uhd|1440p|1080[pi]|720p|576p|480p|360p|240p)(?![a-z0-9])", re.I)
_Q_MAP = {"4k": "2160p", "uhd": "2160p", "1080i": "1080p"}
_DOTTED = re.compile(r"(?<=[A-Za-z\)\]] )(\d{1,2})\.(\d{2})(?![\d.]|p\b)")      # 'Criminal Minds 1.01'

_TECH = re.compile(
    r"(?<![a-z0-9])(?:2160p|4k|uhd|1440p|1080[pi]|720p|576p|480p|360p|240p|"
    r"web[ -]?dl|web[ -]?rip|blu[ -]?ray|bdrip|brrip|hdrip|hdtv|dvdrip|dvdscr|"
    r"hdcam|camrip|hdts|hdtc|predvd|pdvd|hevc|x26[45]|h ?26[45]|10bit|aac\d?|ac3|"
    r"ddp?\d|atmos|amzn|dsnp|hmax|zee5|dual audio|esubs?|proper|repack)(?![a-z0-9])", re.I)

_W_EP = r"(?:episodio|episode|epi|eps|ep|e)"
_EP_MAIN = re.compile(          # S01E02 / S01 E02 / S1_Eps_1 / S15_Episode_36 / S 4 E3 / S01E02-E03 / E01 to E09
    r"(?<![a-z0-9])s[ ._\-\u2013\u2014]?(?P<s>\d{1,2})\s*[ ._\-\u2013\u2014]?\s*" + _W_EP + r"\s*[ ._\-\u2013\u2014]?\s*(?P<e>\d{1,4})"
    r"(?:\s*(?:-|e|&|\+|to)\s*e?(?P<e2>\d{1,4}))?(?!\d)", re.I)
_EP_NXN = re.compile(r"(?<![a-z0-9])(?P<s>\d{1,2})x(?P<e>\d{1,3})(?![a-z0-9])", re.I)                 # 1x02, 5x1
_EP_NE = re.compile(r"(?<![a-z0-9])(?P<s>\d{1,2})e(?P<e>\d{2})(?![a-z0-9])", re.I)                          # airwolf.03e01
_EP_SEASON_EP = re.compile(          # Season 1 Episode 2 / Temporada 1 Capitulo 2 / saison 1 episode 3
    r"(?<![a-z0-9])(?:season|temporada|saison|staffel)\s*(?P<s>\d{1,2})\s*[,\-\u2013]*\s*"
    r"(?:cap[i\u00ed]tulo|capitulo|cap|[e\u00e9]pisode|episodio|episode|ep|e)\s*[ ._-]?(?P<e>\d{1,4})(?![a-z0-9])", re.I)
_EP_NTH = re.compile(r"(?<![a-z0-9])(?P<s>\d{1,2})(?:st|nd|rd|th)\s+season\s*[-\u2013:]?\s*(?P<e>\d{1,3})(?![a-z0-9])", re.I)
_EP_WORD = re.compile(          # Episode 5 / Episode-2 / Capitulo 37 / Ep.12
    r"(?<![a-z0-9])(?:episodio|episode|[e\u00e9]pisode|epi|eps|ep|cap[i\u00ed]tulo|capitulo|cap)\.?[ ._\-\u2013\u2014]*(?P<e>\d{1,3})(?![a-z0-9])", re.I)
_EP_S_BARE = re.compile(r"(?<![a-z0-9])s(?P<s>\d{1,2})[ ._-]+(?P<e>\d{1,3})(?![a-z0-9])", re.I)        # 's01 04'
_EP_E = re.compile(r"(?<![a-z0-9])e[ ]?(?P<e>\d{1,3})(?![a-z0-9])", re.I)                             # 'Gabriela E37', 'Dolunay-E03'
_EP_SEASON = re.compile(r"(?<![a-z0-9])(?:season\s*|s)(?P<s>\d{1,2})(?![a-z0-9])", re.I)                # season pack

_BARE_RES = re.compile(r"(?<![a-z0-9])(?:480|576|720|1080|2160)(?![a-z0-9])")      # "…New Black 720" (the p was cut off)
_EP_PATTERNS = [_EP_MAIN, _EP_NXN, _EP_NE, _EP_SEASON_EP, _EP_NTH, _EP_WORD, _EP_S_BARE, _EP_E, _EP_SEASON]

_LANG_MAP = {
    "tamil": "Tamil", "tam": "Tamil", "telugu": "Telugu", "tel": "Telugu",
    "hindi": "Hindi", "hin": "Hindi", "malayalam": "Malayalam", "mal": "Malayalam",
    "kannada": "Kannada", "kan": "Kannada", "english": "English", "eng": "English",
    "korean": "Korean", "kor": "Korean", "japanese": "Japanese", "spanish": "Spanish",
    "french": "French", "german": "German", "chinese": "Chinese", "russian": "Russian",
    "bengali": "Bengali", "marathi": "Marathi", "punjabi": "Punjabi", "urdu": "Urdu",
    "thai": "Thai", "turkish": "Turkish", "italian": "Italian",
    "dual": "Multi", "multi": "Multi",
}
_LANG_TOKENS = {k for k in _LANG_MAP if len(k) > 3 and k not in ("dual", "multi")}


def _prep(raw: str, keep_brackets: bool = False, junk=None, handles=frozenset()) -> str:
    s = raw or ""
    if "%" in s and re.search(r"%[0-9A-Fa-f]{2}", s):
        s = unquote(s)                                             # 'Rabbit%202019%20720p'
    s = _SYMS.sub(" ", s.strip())                                   # ™ emoji arrows
    s = _EXT_RE.sub("", s)
    s = re.sub(r"https?://\S+|www\.\S+", " ", s, flags=re.I)
    s = _HANDLE.sub(lambda m: _handle_sub(m, handles), s)           # @sponsor tags
    s = re.sub(r"[@\uff20]", " ", s)                                # a lone '@'
    s = _DOTTED.sub(r" S\1E\2 ", s)                                 # 'Criminal Minds 1.01' -> S1E01
    if not keep_brackets:
        s = re.sub(r"\[[^\]]*\]|\{[^}]*\}", " ", s)                 # [tags] {tags}
    s = re.sub(r"[\[\]{}]", " ", s)
    s = re.sub(r"[._]+", " ", s)
    s = (junk or _DEFAULT_JUNK_RE).sub(" ", s)                      # site / sponsor words
    s = re.sub(r"\s+", " ", s).strip(" -\u2013\u2014|")
    return s


def _clean_title(t: str) -> str:
    t = _YEAR_PAREN.sub(" ", t)
    t = re.sub(r"[()]", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -\u2013\u2014:,|.")
    words = t.split()
    while len(words) > 1 and words[-1].lower() in _LANG_TOKENS:
        words.pop()
    return " ".join(words)


_LEAD = re.compile(r"^(\d{1,4})(?!\d)(?=\s|$|[-:)\].])")
_LEAD_PREFIX = re.compile(
    r"^\s*(?:(?:0\d{1,3})\s*(?:[-:._\u2013\u2014)\]]+\s*)?|(?:\d{1,4})\s*[-:._\u2013\u2014)\]]+\s*)",
)


def lead_number(raw: str):
    """'001 - Boruto Uzumaki!.mkv' -> 1 ; '12.mkv' -> 12 ; 'Dark S01E01' -> None"""
    for keep in (False, True):
        m = _LEAD.match(_prep(raw, keep))
        if m:
            return int(m.group(1))
    return None


def parse_name(raw: str, fallback: str = "", junk=None, handles=frozenset(), _depth: int = 0) -> dict:
    """Turn a messy file name into structured info.

    returns: kind ('series'|'movie'), title, year, season, episode (0 = season pack),
             episode_end, quality, lang
    """
    s = _prep(raw, False, junk, handles)
    if not _HAS_LETTER.search(s):
        s = _prep(raw, True, junk, handles)
    if not _HAS_LETTER.search(s) and fallback:
        s = _prep(fallback, False, junk, handles)
    full = _prep(raw or fallback, True, junk, handles)

    season = episode = episode_end = None
    m_ep = None
    for pat in _EP_PATTERNS:
        m = pat.search(s)
        if m:
            gd = m.groupdict()
            season = int(gd["s"]) if gd.get("s") else 1
            episode = int(gd["e"]) if gd.get("e") else 0
            e2 = gd.get("e2")
            episode_end = int(e2) if e2 and int(e2) > episode else None
            m_ep = m
            break

    year = None
    cut = len(s)
    if m_ep:
        cut = m_ep.start()
        ym = _YEAR_PAREN.search(s[:cut])
        if ym:
            year = int(ym.group(1))
    else:
        pm = list(_YEAR_PAREN.finditer(s))
        if pm:
            year, cut = int(pm[-1].group(1)), pm[-1].start()
        else:
            ys = [x for x in _YEAR_ANY.finditer(s) if x.start() > 0]
            if ys:
                year, cut = int(ys[-1].group(1)), ys[-1].start()
    tm = _TECH.search(s)
    if tm and tm.start() > 0:
        cut = min(cut, tm.start())

    title = _clean_title(s[:cut])

    if m_ep:
        # Explicit episode tags are authoritative.  Remove collection-style prefixes
        # such as "001 - " without changing the title of normal series names.
        pm = _LEAD_PREFIX.match(title)
        if pm:
            candidate = title[pm.end():].strip()
            if candidate:
                title = candidate

    if not m_ep and year and title and len(re.sub(r"[^A-Za-z]", "", title)) <= 4 and title == title.upper():
        # "CG 1966 06 Walk, Don't Run": initials + year + running number + the real title
        after = re.sub(r"^\(?\s*(?:19|20)\d\d\s*\)?", "", s[cut:]).strip()
        m_idx = re.match(r"(\d{1,3})[\s.\-]+(?=[^\W\d_])", after)
        if m_idx:
            rest_t = after[m_idx.end():]
            tm_ = _TECH.search(rest_t)
            cand = _clean_title(rest_t[:tm_.start()] if tm_ and tm_.start() > 0 else rest_t)
            if len(re.sub(r"[^A-Za-z]", "", cand)) >= 3:
                title = cand

    if not title and m_ep:
        # "S01E02The Elusive Samurai - [Dual] 720p": a name GLUED to the tag is the series name.
        # "S01E01.Revolution.2012.HDTV" / "S01E01 Project Loki 2026 720p": a name followed by a year or quality
        #   tag is the series name too.  "S01E02 - Title" / "Episode 4   About a Girl" is an episode title -> Unknown.
        after = s[m_ep.end():]
        rest = after.lstrip()
        glued = after[:1].isalpha()
        marker = None
        if not glued and rest[:1].isalpha() and not re.match(r"\s*[-\u2013\u2014:|]", after):
            for rx in (_TECH, _YEAR_ANY, _BARE_RES):
                mm = rx.search(rest)
                if mm and mm.start() > 0:
                    marker = mm.start() if marker is None else min(marker, mm.start())
        if glued or marker:
            src = after if glued else rest
            c2 = len(src) if glued else marker
            if glued:
                for rx in (_TECH, _YEAR_PAREN):
                    mm = rx.search(after)
                    if mm:
                        c2 = min(c2, mm.start())
            title = _clean_title(src[:c2])

    if not title and fallback and _depth == 0 and fallback != raw:
        fb = parse_name(fallback, junk=junk, handles=handles, _depth=1)
        title = fb["title"] if fb["title"] != "Unknown" else ""
        year = year or fb["year"]
    if not title:
        # "EP13 Gotta_Run@Pleasure_Zone" / "@Doraemon_Tamil Episode 5": the sponsor handle IS the show
        for tok in _HANDLE.findall(raw or ""):
            cand = re.sub(r"[_\s]+", " ", tok).strip()
            if len(cand) >= 3 and tok.lower() not in _GENERIC_HANDLES and tok.count("_") < 3:
                title = smart_title(cand)
                break
    if not title:
        title = "Unknown"

    q = _QUALITY.search(full)
    quality = None
    if q:
        quality = q.group(1).lower()
        quality = _Q_MAP.get(quality, quality)

    lang_src = re.sub(re.escape(title), " ", full, count=1, flags=re.I) if title != "Unknown" else full
    langs = []
    for tok in re.findall(r"[a-z]+", lang_src.lower()):
        lg = _LANG_MAP.get(tok)
        if lg and lg not in langs:
            langs.append(lg)

    return {
        "kind": "series" if m_ep else "movie",
        "title": smart_title(title),
        "year": year,
        "season": season,
        "episode": episode,
        "episode_end": episode_end,
        "quality": quality,
        "lang": "/".join(langs) if langs else None,
    }


def parse_episode_query(q: str):
    """'into the night s01e03' -> ('into the night', 1, 3);  'dark season 2' -> ('dark', 2, None)"""
    for pat in (_EP_MAIN, _EP_NXN, _EP_SEASON_EP, _EP_SEASON):
        m = pat.search(q)
        if m:
            gd = m.groupdict()
            e = int(gd["e"]) if gd.get("e") else None
            rest = (q[:m.start()] + " " + q[m.end():]).strip()
            return rest, int(gd["s"]), e
    return q, None, None