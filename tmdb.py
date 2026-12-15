"""tmdb.py - tiny async client for The Movie Database (free for non-commercial use, attribution required).

How the bot uses it (1 request per title, ~3 per second in the background):
    search -> best match -> poster, plot, rating, year, genres  (stored in SQLite, refreshed every ~6 months)
"""
import asyncio
import re

import httpx
from rapidfuzz import fuzz

from common import norm

BASE = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/w500"
NOTICE = "This product uses the TMDB API but is not endorsed or certified by TMDB."


def clean_query(name):
    """'Archer 2009' -> ('Archer', 2009) ; 'Dune (2021) (Tamil)' -> ('Dune', 2021)"""
    year = None
    m = re.search(r"\(?\b((?:19|20)\d\d)\b\)?\s*$", name)
    if m and m.start() > 0:
        year, name = int(m.group(1)), name[:m.start()]
    name = re.sub(r"\([^)]*\)", " ", name)
    return re.sub(r"\s+", " ", name).strip(" -:,"), year


def _year(r):
    d = r.get("release_date") or r.get("first_air_date") or ""
    return int(d[:4]) if d[:4].isdigit() else None


class TMDB:
    def __init__(self, api_key="", token="", language="en-US"):
        self.key, self.token, self.lang = api_key, token, language
        self._client = None
        self.genres = {}

    @property
    def enabled(self):
        return bool(self.key or self.token)

    def _c(self):
        if self._client is None:
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            self._client = httpx.AsyncClient(base_url=BASE, headers=headers, timeout=15)
        return self._client

    async def get(self, path, **params):
        if not self.token:
            params["api_key"] = self.key
        params.setdefault("language", self.lang)
        for _ in range(3):
            r = await self._c().get(path, params=params)
            if r.status_code == 429:
                await asyncio.sleep(int(r.headers.get("Retry-After", "2")) + 1)
                continue
            if r.status_code >= 500:
                await asyncio.sleep(3)
                continue
            r.raise_for_status()
            return r.json()
        raise RuntimeError("TMDB is not answering")

    async def load_genres(self):
        for media in ("movie", "tv"):
            for g in (await self.get(f"/genre/{media}/list")).get("genres", []):
                self.genres[g["id"]] = g["name"]

    def _pack(self, media, r):
        gen = [g["name"] for g in r.get("genres", [])] or [self.genres[i] for i in r.get("genre_ids", []) if i in self.genres]
        return {"tmdb_id": r["id"], "media": media, "name": r.get("name") or r.get("title") or "",
                "poster": r.get("poster_path"), "overview": r.get("overview") or "",
                "rating": float(r.get("vote_average") or 0), "votes": int(r.get("vote_count") or 0),
                "year": _year(r), "genres": gen}

    async def match(self, media, title, year=None):
        """best TMDB result for a title, or None when nothing is close enough"""
        query, y2 = clean_query(title)
        year = year or y2
        if len(norm(query)) < 2:
            return None
        params = {"query": query, "include_adult": "false"}
        if year:
            params["first_air_date_year" if media == "tv" else "primary_release_year"] = year
        results = (await self.get(f"/search/{media}", **params)).get("results", [])
        if not results and year:                               # the year in a file name is often off
            params.pop("first_air_date_year", None)
            params.pop("primary_release_year", None)
            results = (await self.get(f"/search/{media}", **params)).get("results", [])
        qn, best, best_s = norm(query), None, 0
        for r in results[:10]:
            names = [r.get("name") or r.get("title") or "", r.get("original_name") or r.get("original_title") or ""]
            ratio = max(fuzz.ratio(qn, norm(n)) for n in names if n) if any(names) else 0
            ry = _year(r)
            s = ratio + (8 if year and ry and abs(ry - year) <= 1 else 0) - (15 if year and ry and abs(ry - year) > 2 else 0) \
                + min(r.get("popularity") or 0, 100) / 25
            if ratio >= 88 and s > best_s:
                best, best_s = r, s
        return self._pack(media, best) if best else None

    async def collection(self, cid):
        """a TMDB movie collection (franchise): poster + plot"""
        r = await self.get(f"/collection/{cid}")
        return {"tmdb_id": r["id"], "media": "collection", "name": r.get("name") or "", "poster": r.get("poster_path"),
                "overview": r.get("overview") or "", "rating": 0.0, "votes": 0, "year": None, "genres": []}

    async def person_search(self, name):
        r = await self.get("/search/person", query=name, include_adult="false")
        return [{"id": p["id"], "name": p["name"], "known": p.get("known_for_department") or "",
                 "profile": p.get("profile_path")}
                for p in r.get("results", [])[:5]]

    async def person_credits(self, pid):
        """main-cast credits: top-billed first. Returns [(media, tmdb_id, title_name, year, order)]"""
        r = await self.get(f"/person/{pid}/combined_credits")
        out = []
        for c in r.get("cast", []):
            media = c.get("media_type")
            if media not in ("movie", "tv"):
                continue
            name = c.get("title") or c.get("name") or ""
            date = c.get("release_date") or c.get("first_air_date") or ""
            year = int(date[:4]) if date[:4].isdigit() else None
            try:
                order = int(c.get("order", 999))
            except (TypeError, ValueError):
                order = 999
            out.append((media, c["id"], name, year, order))
        return out

    async def by_id(self, media, tmdb_id):
        return self._pack(media, await self.get(f"/{media}/{tmdb_id}"))

    async def close(self):
        if self._client:
            await self._client.aclose()