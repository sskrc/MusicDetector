"""Shared logic for the CLI and the GUI: identify a file, then write the result."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import sources
from .filename import queries_for_file
from .local import read_local
from .matcher import artist_evidence, find_best
from .models import LocalInfo, Lyrics, Match, Query
from .textutil import artist_similarity, norm
from .writer import choose_lyrics_text, plan_changes, write

Log = Callable[[str], None]


@dataclass
class Options:
    force: bool = False
    countries: list = field(default_factory=lambda: ["JP", "US"])
    use_musicbrainz: bool = True
    cover: bool = True
    lyrics: bool = True
    lrc: bool = True
    embed_synced: bool = False
    cover_file: bool = False


@dataclass
class Analysis:
    path: str
    info: LocalInfo
    queries: list = field(default_factory=list)
    ranked: list = field(default_factory=list)  # list[Match], best first
    raw: str = ""
    fingerprint_error: Optional[str] = None

    @property
    def best(self) -> Optional[Match]:
        return self.ranked[0] if self.ranked else None

    def artist_confirmed(self, m: Optional[Match] = None) -> bool:
        """Is the artist backed by something other than 'same title exists'?"""
        m = m or self.best
        if m is None:
            return False
        for q in self.queries:
            if not q.artist:
                continue
            # folder names ("お気に入り", "bench"...) are weak hints: demand a near-exact match
            need = 0.9 if q.source == "folder" else 0.8
            if artist_similarity(q.artist, m.artist) >= need:
                return True
        title_only = [q for q in self.queries if not q.artist] or [None]
        return any(artist_evidence(m, q, self.raw)[0] for q in title_only)


def identify(path: str, opts: Options, *, artist: Optional[str] = None,
             title: Optional[str] = None, log: Log = lambda s: None,
             info: Optional[LocalInfo] = None) -> Analysis:
    info = info or read_local(path)
    a = Analysis(path=path, info=info)
    if info.error:
        return a
    cur = info.tags
    queries: list[Query] = []
    if title:
        queries.append(Query(title=title, artist=artist, source="manual", weight=1.0))
    elif sources.acoustid_available():
        try:
            queries += sources.acoustid_lookup(path, info.duration)
        except Exception as e:  # bad key / network: fall back to the file name
            a.fingerprint_error = str(e)
            log(f"指紋照合エラー (ファイル名で続行): {e}")
    if not title:
        queries += queries_for_file(path, cur)
        if artist:
            queries = [Query(title=q.title, artist=artist, source="manual", weight=1.0)
                       for q in queries if q.artist is None] + queries
    a.queries = queries
    if not queries:
        return a
    a.raw = " ".join(filter(None, [os.path.basename(path), cur.get("title"), cur.get("artist"),
                                   artist]))
    _best, a.ranked = find_best(
        queries, info.duration, a.raw, countries=opts.countries,
        use_musicbrainz=opts.use_musicbrainz,
        album_hint=cur.get("album") or os.path.basename(os.path.dirname(os.path.abspath(path))),
        log=log)
    return a


def fetch_lyrics(m: Match, duration: Optional[float]) -> Optional[Lyrics]:
    try:
        return sources.fetch_lyrics(m, duration)
    except Exception:
        return None


@dataclass
class Plan:
    fields: dict
    cover: bool
    lyrics_text: Optional[str]
    lrc: bool

    def items(self) -> list[str]:
        return list(self.fields) + (["cover"] if self.cover else []) \
            + (["lyrics"] if self.lyrics_text else []) + ([".lrc"] if self.lrc else [])


def make_plan(a: Analysis, m: Match, ly: Optional[Lyrics], opts: Options) -> Plan:
    info = a.info
    fields = plan_changes(info.tags, m.tag_dict(), opts.force)
    want_cover = bool(opts.cover and m.cover_url and (opts.force or not info.has_cover))
    text = choose_lyrics_text(ly, opts.embed_synced) if (ly and opts.lyrics) else None
    if text and info.has_lyrics and not opts.force:
        text = None
    lrc_path = os.path.splitext(a.path)[0] + ".lrc"
    want_lrc = bool(opts.lyrics and opts.lrc and ly and ly.synced
                    and (opts.force or not os.path.exists(lrc_path)))
    return Plan(fields=fields, cover=want_cover, lyrics_text=text, lrc=want_lrc)


def apply(a: Analysis, m: Match, ly: Optional[Lyrics], plan: Plan, opts: Options,
          log: Log = lambda s: None, cover_data: Optional[tuple] = None) -> list[str]:
    """Write to disk. Returns the list of written items. Raises on write failure."""
    cover = cover_data
    want_cover = plan.cover
    if (want_cover or opts.cover_file) and cover is None:
        cover = sources.download_cover(m)
        if cover is None:
            log("ジャケット: ダウンロードできませんでした")
            want_cover = False
    if plan.fields or want_cover or plan.lyrics_text:
        write(a.path, a.info.format, plan.fields, cover if want_cover else None,
              plan.lyrics_text)
    written = list(plan.fields) + (["cover"] if want_cover else []) \
        + (["lyrics"] if plan.lyrics_text else [])
    if plan.lrc and ly and ly.synced:
        with open(os.path.splitext(a.path)[0] + ".lrc", "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(ly.synced.rstrip() + "\n")
        written.append(".lrc")
    if opts.cover_file and cover:
        ext = ".png" if cover[1] == "image/png" else ".jpg"
        with open(os.path.splitext(a.path)[0] + ext, "wb") as fh:
            fh.write(cover[0])
        written.append("cover-file")
    return written
