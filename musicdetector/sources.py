"""Online sources: iTunes Search, MusicBrainz (+ Cover Art Archive), LRCLIB, AcoustID."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from typing import Optional

import urllib.error

from . import config, http
from .models import Lyrics, Match, Query
from .textutil import artist_similarity, title_similarity

# ---------------------------------------------------------------- iTunes


def itunes_search(q: Query, country: str = "JP", limit: int = 15) -> list[Match]:
    term = f"{q.artist} {q.title}" if q.artist else q.title
    params = {"term": term, "country": country, "media": "music", "entity": "song",
              "limit": limit}
    if country.upper() == "JP":
        params["lang"] = "ja_jp"
    data = http.get_json("https://itunes.apple.com/search", params, min_interval=0.5)
    out = []
    for r in (data or {}).get("results", []):
        if r.get("kind") != "song":
            continue
        art = r.get("artworkUrl100") or ""
        cover = re.sub(r"/\d+x\d+bb\.", "/1200x1200bb.", art) if art else None
        fallbacks = [re.sub(r"/\d+x\d+bb\.", "/600x600bb.", art), art] if art else []
        out.append(Match(
            title=r.get("trackName", ""),
            artist=r.get("artistName", ""),
            album=r.get("collectionName"),
            album_artist=r.get("collectionArtistName") or r.get("artistName"),
            track_number=r.get("trackNumber"),
            track_total=r.get("trackCount"),
            disc_number=r.get("discNumber"),
            disc_total=r.get("discCount"),
            year=(r.get("releaseDate") or "")[:4] or None,
            genre=r.get("primaryGenreName"),
            duration=(r["trackTimeMillis"] / 1000) if r.get("trackTimeMillis") else None,
            cover_url=cover,
            cover_fallback_urls=fallbacks,
            source=f"itunes:{country.upper()}",
            source_id=str(r.get("trackId", "")),
        ))
    return out


# ---------------------------------------------------------------- MusicBrainz

MB = "https://musicbrainz.org/ws/2"


def _lucene_escape(s: str) -> str:
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", s)


def musicbrainz_search(q: Query, limit: int = 10) -> list[Match]:
    query = f'recording:"{_lucene_escape(q.title)}"'
    if q.artist:
        query += f' AND artist:"{_lucene_escape(q.artist)}"'
    data = http.get_json(f"{MB}/recording/", {"query": query, "fmt": "json", "limit": limit},
                         min_interval=1.1)
    out = []
    for r in (data or {}).get("recordings", []):
        artist = "".join(c.get("name", "") + c.get("joinphrase", "")
                         for c in r.get("artist-credit", []))
        releases = r.get("releases") or []
        # Prefer official albums, then singles, avoid compilations/live
        def rank(rel):
            rg = rel.get("release-group") or {}
            sec = rg.get("secondary-types") or []
            return (rel.get("status") != "Official",
                    "Compilation" in sec or "Live" in sec,
                    {"Album": 0, "Single": 1, "EP": 2}.get(rg.get("primary-type"), 3),
                    rel.get("date") or "9999")
        rel = sorted(releases, key=rank)[0] if releases else {}
        medium = (rel.get("media") or [{}])[0]
        track = (medium.get("track") or [{}])[0]
        try:
            track_no = int(track.get("number")) if track.get("number") else None
        except ValueError:
            track_no = None
        rg = rel.get("release-group") or {}
        covers = []
        if rel.get("id"):
            covers.append(f"https://coverartarchive.org/release/{rel['id']}/front-1200")
        if rg.get("id"):
            covers.append(f"https://coverartarchive.org/release-group/{rg['id']}/front-1200")
        rel_artist = "".join(c.get("name", "") + c.get("joinphrase", "")
                             for c in rel.get("artist-credit", [])) or artist
        out.append(Match(
            title=r.get("title", ""),
            artist=artist,
            album=rel.get("title"),
            album_artist=rel_artist,
            track_number=track_no,
            track_total=medium.get("track-count"),
            disc_number=medium.get("position"),
            year=(rel.get("date") or r.get("first-release-date") or "")[:4] or None,
            duration=(r["length"] / 1000) if r.get("length") else None,
            cover_url=covers[0] if covers else None,
            cover_fallback_urls=covers[1:],
            source="musicbrainz",
            source_id=r.get("id", ""),
        ))
    return out


# ---------------------------------------------------------------- AcoustID (optional)


def acoustid_key() -> Optional[str]:
    return config.get("acoustid_api_key", env="ACOUSTID_API_KEY")


def fingerprint_tool() -> Optional[str]:
    """'fpcalc' if installed, else 'ffmpeg' if it was built with chromaprint."""
    if shutil.which("fpcalc"):
        return "fpcalc"
    if shutil.which("ffmpeg"):
        try:
            res = subprocess.run(["ffmpeg", "-hide_banner", "-muxers"], capture_output=True,
                                 text=True, timeout=20, encoding="utf-8", errors="replace")
            if re.search(r"\bchromaprint\b", res.stdout):
                return "ffmpeg"
        except Exception:
            pass
    return None


def acoustid_available() -> bool:
    return bool(acoustid_key()) and fingerprint_tool() is not None


def fingerprint(path: str, duration: Optional[float] = None) -> Optional[tuple[int, str]]:
    """Return (duration seconds, base64 compressed chromaprint) like fpcalc does."""
    tool = fingerprint_tool()
    if tool == "fpcalc":
        res = subprocess.run(["fpcalc", "-json", path], capture_output=True, text=True,
                             timeout=120, encoding="utf-8")
        fp = json.loads(res.stdout)
        return int(fp["duration"]), fp["fingerprint"]
    if tool == "ffmpeg" and duration:
        # same as fpcalc: first 120 s, algorithm 2 (ffmpeg's default "1"), base64 output
        res = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path,
                              "-t", "120", "-ac", "2", "-f", "chromaprint",
                              "-fp_format", "base64", "-"],
                             capture_output=True, timeout=120)
        fp = res.stdout.decode("ascii", "ignore").strip()
        if res.returncode == 0 and fp:
            return int(duration), fp
    return None


def acoustid_lookup(path: str, duration: Optional[float] = None) -> list[Query]:
    """Fingerprint the audio and ask AcoustID what it is."""
    fp = fingerprint(path, duration)
    if not fp:
        return []
    try:
        data = http.get_json("https://api.acoustid.org/v2/lookup", {
            "client": acoustid_key(), "meta": "recordings", "duration": fp[0],
            "fingerprint": fp[1],
        }, min_interval=0.4)  # AcoustID allows 3 requests/second
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8"))["error"]["message"]
        except Exception:
            msg = str(e)
        raise RuntimeError(f"AcoustID: {msg}") from None
    out = []
    for res in (data or {}).get("results", [])[:3]:
        score = float(res.get("score", 0))
        if score < 0.5:
            continue
        for rec in res.get("recordings", [])[:3]:
            if not rec.get("title"):
                continue
            artist = "".join(a.get("name", "") + a.get("joinphrase", "")
                             for a in rec.get("artists", []))
            out.append(Query(title=rec["title"], artist=artist or None,
                             source="fingerprint", weight=min(1.0, 0.5 + score / 2)))
    return out


# ---------------------------------------------------------------- Cover download


def download_cover(m: Match) -> Optional[tuple[bytes, str]]:
    for url in [m.cover_url, *m.cover_fallback_urls]:
        if not url:
            continue
        try:
            body = http.get(url, retries=1)
        except Exception:
            continue
        if not body or len(body) < 1000:
            continue
        if body[:3] == b"\xff\xd8\xff":
            return body, "image/jpeg"
        if body[:8] == b"\x89PNG\r\n\x1a\n":
            return body, "image/png"
    return None


# ---------------------------------------------------------------- LRCLIB lyrics

LRCLIB = "https://lrclib.net/api"


def _lyrics_from(r: dict) -> Lyrics:
    return Lyrics(plain=r.get("plainLyrics") or None, synced=r.get("syncedLyrics") or None,
                  instrumental=bool(r.get("instrumental")))


def fetch_lyrics(m: Match, duration: Optional[float]) -> Optional[Lyrics]:
    dur = duration or m.duration
    # 1) exact signature match
    if dur and m.album:
        try:
            r = http.get_json(f"{LRCLIB}/get", {"track_name": m.title, "artist_name": m.artist,
                                                "album_name": m.album, "duration": round(dur)})
        except Exception:
            r = None
        if r and (r.get("plainLyrics") or r.get("syncedLyrics") or r.get("instrumental")):
            return _lyrics_from(r)
    # 2) search and pick the best candidate
    try:
        results = http.get_json(f"{LRCLIB}/search", {"track_name": m.title,
                                                     "artist_name": m.artist}) or []
        if not results:
            results = http.get_json(f"{LRCLIB}/search", {"q": f"{m.artist} {m.title}"}) or []
    except Exception:
        return None
    best, best_score = None, 0.0
    for r in results:
        if not (r.get("plainLyrics") or r.get("syncedLyrics") or r.get("instrumental")):
            continue
        s = 0.55 * title_similarity(m.title, r.get("trackName", "")) \
            + 0.35 * artist_similarity(m.artist, r.get("artistName", ""))
        if dur and r.get("duration"):
            diff = abs(dur - r["duration"])
            s += 0.10 if diff <= 3 else (0.05 if diff <= 8 else -0.2)
        if r.get("syncedLyrics"):
            s += 0.02
        if s > best_score:
            best, best_score = r, s
    if best is None or best_score < 0.7:
        return None
    return _lyrics_from(best)
