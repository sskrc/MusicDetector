"""Turn a messy file name (or title tag) into candidate (artist, title) guesses.

Handles typical names such as:
  01. Queen - Bohemian Rhapsody.mp3
  YOASOBI「夜に駆ける」 Official Music Video [x8VYWazR5mE].m4a
  【MV】夜に駆ける / YOASOBI.opus
  Artist_-_Title_(Lyrics).mp3
"""

from __future__ import annotations

import os
import re

from .models import Query
from .textutil import nfkc

_YTID_RE = re.compile(r"\s*[\[\(][A-Za-z0-9_-]{11}[\]\)]\s*$")
_NOISE_WORDS = (
    r"official|music\s*video|video|m/?v|p/?v|audio|lyrics?|lyric\s*video|visuali[sz]er|"
    r"hd|hq|4k|1080p|720p|full(?:\s*ver(?:sion)?\.?)?|topic|公式|歌詞付?き?|字幕|高音質|"
    r"フル|ミュージックビデオ|オフィシャル|free\s*download|subbed|sub|eng\s*sub|romaji|"
    r"color\s*coded"
)
_NOISE_BRACKET_RE = re.compile(
    r"[\(\[（［【〔<《]\s*[^\)\]）］】〕>》]*?(?:" + _NOISE_WORDS + r")[^\)\]）］】〕>》]*?[\)\]）］】〕>》]",
    re.I,
)
_NOISE_TAIL_RE = re.compile(
    r"(?:\s+|^)(?:official\s+(?:music\s+)?video|official\s+audio|official\s+mv|music\s+video|"
    r"lyric\s+video|lyrics|mv|pv|official|audio)\s*$",
    re.I,
)
_TRACKNO_RE = re.compile(r"^\s*(?:\d{1,3}\s*[.\-_)]\s*|0\d\s+|\d{1,2}-\d{1,3}\s+)(?=\S)")
_JP_QUOTE_RE = re.compile(r"^(?P<a>[^「『]+?)\s*[「『](?P<t>[^」』]+)[」』]\s*(?P<rest>.*)$")
_JP_QUOTE_FIRST_RE = re.compile(r"^[「『](?P<t>[^」』]+)[」』]\s*(?P<rest>.*)$")
_LENTICULAR_RE = re.compile(r"^【(?P<a>[^】]+)】\s*(?P<t>.+)$")
_SPLIT_RE = re.compile(r"\s+[-–—―~〜]\s+|\s*[／]\s*|\s+/\s+")


_ARTIST_NOISE_RE = re.compile(r"(?i)(?:^|(?<=\s))(?:official\s+)?(?:mv|pv|music\s+video|official)(?=\s|$)")
_TAIL_MVPV_RE = re.compile(r"(?i)(?<=[」』】\)])\s*(?:mv|pv)$")


def _tidy(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" -–—_.・|")
    return s.strip()


def clean(raw: str) -> str:
    # "/" can't be in a Windows file name: people use "／", and yt-dlp writes "⧸".
    for slash in ("／", "⧸", "∕"):
        raw = raw.replace(slash, " / ")
    s = nfkc(raw)
    s = _YTID_RE.sub("", s)
    if " " not in s and "_" in s:
        s = s.replace("_", " ")
    prev = None
    while prev != s:
        prev = s
        s = _NOISE_BRACKET_RE.sub(" ", s)
        s = _NOISE_TAIL_RE.sub(" ", _tidy(s))
    s = _TRACKNO_RE.sub("", s)
    s = _TAIL_MVPV_RE.sub("", s)
    return _tidy(s)


def parse(raw: str, source: str = "filename", weight: float = 1.0) -> list[Query]:
    s = clean(raw)
    if not s:
        return []
    out: list[Query] = []

    def add(artist, title, w):
        title = _tidy(_TAIL_MVPV_RE.sub("", title or ""))
        artist = _tidy(_ARTIST_NOISE_RE.sub(" ", artist)) if artist else None
        if not title:
            return
        out.append(Query(title=title, artist=artist or None, source=source, weight=w * weight))

    m = _JP_QUOTE_RE.match(s)
    if m:
        add(m["a"], m["t"], 1.0)
    m = _JP_QUOTE_FIRST_RE.match(s)
    if m:
        add(m["rest"] or None, m["t"], 0.9)
    m = _LENTICULAR_RE.match(s)
    if m:
        add(m["a"], m["t"], 0.8)
        s = _tidy(m["t"]) if _SPLIT_RE.search(m["t"]) else s

    # A hyphen without spaces is NOT a separator: "Anti-Hero", "Bling-Bang-Bang-Born".
    # ("Artist-Title" glued names are still found through the title-only guess.)
    parts = [p for p in (_tidy(x) for x in _SPLIT_RE.split(s)) if p]
    if len(parts) >= 2:
        left, right = parts[0], " ".join(parts[1:])
        uses_slash = bool(re.search(r"\s/\s|／", s))
        add(left, right, 1.0)
        add(right, left, 0.95 if uses_slash else 0.75)
        if len(parts) > 2:
            add(" ".join(parts[:-1]), parts[-1], 0.7)
    add(None, s, 0.6)

    seen, uniq = set(), []
    for q in out:
        if q.key() not in seen:
            seen.add(q.key())
            uniq.append(q)
    return uniq


_GENERIC_RE = re.compile(
    r"(?i)^(?:track|トラック|audio|sound|music|song|untitled|unknown|無題|新規録音|録音|"
    r"recording|rec|voice|ボイスメモ|output|file|new|sample|test|mp3|dl|download)?[\s_\-#.]*\d*$"
)


def is_generic(name: str) -> bool:
    """True for names like 'track01', '001', 'Untitled', 'rec_20240101'."""
    s = clean(name)
    return not s or bool(_GENERIC_RE.match(s)) or bool(re.fullmatch(r"[\d\s_\-.]+", s))


def queries_for_file(path: str, tags: dict) -> list[Query]:
    """Build every guess we can from tags, file name and folder names."""
    qs: list[Query] = []
    title, artist = tags.get("title"), tags.get("artist")
    if title and artist:
        qs.append(Query(title=title, artist=artist, source="tags", weight=1.0))
        # yt-dlp style tags: title holds the whole video title
        qs += parse(title, source="tags", weight=0.95)
        qs += [Query(title=q.title, artist=artist, source="tags", weight=0.9)
               for q in parse(title, source="tags") if q.artist is None]
    elif title and not is_generic(title):
        qs += parse(title, source="tags", weight=0.95)

    stem = os.path.splitext(os.path.basename(path))[0]
    fn = [] if is_generic(stem) else parse(stem, source="filename")
    qs += fn

    # Music/Artist/Album/01 Title.mp3 -> use folder names when the file name has no artist
    parent = os.path.basename(os.path.dirname(os.path.abspath(path)))
    grand = os.path.basename(os.path.dirname(os.path.dirname(os.path.abspath(path))))
    if fn and all(q.artist is None for q in fn):
        t = fn[-1].title
        if artist:
            qs.append(Query(title=t, artist=artist, source="tags+filename", weight=0.95))
        for folder, w in ((grand, 0.6), (parent, 0.55)):
            if folder and not re.fullmatch(r"(?i)music|musics|download|downloads|desktop|ミュージック|音楽", folder):
                qs.append(Query(title=t, artist=nfkc(folder), source="folder", weight=w))

    seen, uniq = set(), []
    for q in qs:
        if q.key() not in seen:
            seen.add(q.key())
            uniq.append(q)
    return uniq
