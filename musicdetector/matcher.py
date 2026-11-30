"""Search the sources with every guess and pick the most plausible result."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Callable, Optional

from . import sources
from .models import Match, Query
from .textutil import (artist_similarity, norm, similarity, strip_parens, title_similarity,
                       variant_words_in)

_COMPILATION_RE = re.compile(
    r"(?i)greatest hits|best of|the best|collection|nominees|grammy|now that'?s|hits\b|"
    r"anthology|essentials|playlist|ベスト|コレクション|オムニバス|\bbest\b")
_JA_RE = re.compile(r"[぀-ヿ㐀-鿿]")
_KATAKANA_ONLY_RE = re.compile(r"^[゠-ヿ・ー\s&＆]+$")


def _duration_score(local: Optional[float], remote: Optional[float]) -> Optional[float]:
    if not local or not remote:
        return None
    d = abs(local - remote)
    if d <= 2:
        return 1.0
    if d <= 5:
        return 0.8
    if d <= 10:
        return 0.45
    if d <= 30:
        return 0.15
    return 0.0


def artist_evidence(m: Match, q: Optional[Query], raw_text: str) -> tuple[float, float]:
    """For a title-only guess: (artist found?, title similarity of the remainder).

    The artist counts only if it appears in the file name *outside* the guessed title,
    or if the guess is "Artist Title" glued together and the rest really is the title.
    This stops ".anti. - Hero of Jump" from matching "01 Anti-Hero".
    """
    na = norm(m.artist)
    if len(na) < 2:
        return 0.0, 0.0
    nq = norm(q.title) if q else ""
    rest_raw = norm(raw_text).replace(nq, "", 1) if nq else norm(raw_text)
    if na in rest_raw:
        return 1.0, 0.0
    if nq and na in nq:
        rest = nq.replace(na, "", 1)
        best = max(SequenceMatcher(None, rest, norm(t)).ratio()
                   for t in (m.title, strip_parens(m.title)) if norm(t)) if rest else 0.0
        if best >= 0.85:
            return 1.0, best
    return 0.0, 0.0


def score(m: Match, q: Query, duration: Optional[float], raw_text: str, rank: int = 0,
          album_hint: str = "") -> float:
    ts = title_similarity(q.title, m.title)
    ds = _duration_score(duration, m.duration)
    if q.artist:
        a = artist_similarity(q.artist, m.artist)
        parts = [(ts, 0.55), (a, 0.30)]
    else:
        a, glued_ts = artist_evidence(m, q, raw_text)
        ts = max(ts, glued_ts)
        parts = [(ts, 0.62), (a, 0.23)]
    if ds is not None:
        parts.append((ds, 0.15))
    total_w = sum(w for _, w in parts)
    s = sum(v * w for v, w in parts) / total_w
    if ds is None:
        s *= 0.95  # penalty for not being able to confirm by length
    elif ds == 0.0:
        s -= 0.10  # length is way off: probably another song / version
    # live / remix / karaoke / piano etc. that the user did not ask for
    extra = variant_words_in(m.title) - variant_words_in(raw_text)
    if extra:
        s -= 0.12
    elif m.album and variant_words_in(m.album) - variant_words_in(raw_text):
        s -= 0.08  # e.g. a cover / karaoke / music-box album
    if m.album and album_hint and similarity(m.album, album_hint) >= 0.85:
        s += 0.05  # Artist/Album/track.mp3 folder layout agrees
    elif (m.album_artist or "").lower() == "various artists" or \
            (m.album and _COMPILATION_RE.search(m.album)):
        s -= 0.03  # prefer the original album over compilations
    # JP store spells western artists in katakana ("コールドプレイ"); prefer the
    # original spelling when nothing in the query is Japanese.
    if m.source == "itunes:JP" and _KATAKANA_ONLY_RE.match(m.artist or "") \
            and not _JA_RE.search(m.title or "") and not _JA_RE.search(raw_text):
        s -= 0.06
    # sources list popular results first; use that as a tie-breaker
    s += max(0.0, 0.03 - 0.005 * rank)
    if ts < 0.5:
        s = min(s, ts + 0.15)  # a wrong title can't be rescued by artist/duration
    return max(0.0, min(1.0, s * (0.85 + 0.15 * q.weight)))


def _popularity_bonus(pool: dict[str, Match]) -> None:
    """The original artist usually has the song on several releases (single, album,
    best-of...), a cover artist only once. Reward that a little."""
    ms = list(pool.values())
    for m in ms:
        na, nt = norm(m.artist), norm(strip_parens(m.title))
        n = sum(1 for o in ms if norm(o.artist) == na and norm(strip_parens(o.title)) == nt
                and (o.album or "") != (m.album or ""))
        if n:
            m.score = min(1.0, m.score + min(0.05, 0.02 * n))


def find_best(queries: list[Query], duration: Optional[float], raw_text: str, *,
              countries: list[str], use_musicbrainz: bool = True,
              good_enough: float = 0.88, album_hint: str = "",
              log: Callable[[str], None] = lambda s: None
              ) -> tuple[Optional[Match], list[Match]]:
    """Return (best match, all scored candidates sorted by score)."""
    pool: dict[str, Match] = {}

    def consider(results: list[Match]):
        for rank, m in enumerate(results):
            best_s, best_q = 0.0, None
            for q in queries:
                s = score(m, q, duration, raw_text, rank, album_hint)
                if s > best_s:
                    best_s, best_q = s, q
            key = f"{m.source}:{m.source_id}"
            if key not in pool or pool[key].score < best_s:
                m.score, m.matched_query = best_s, best_q
                pool[key] = m

    def best() -> Optional[Match]:
        return max(pool.values(), key=lambda m: m.score, default=None)

    ordered = sorted(queries, key=lambda q: -q.weight)[:5]
    # Always try every strong guess (e.g. both "A / B" orders) before stopping early,
    # otherwise a lucky hit on the wrong order wins ("Bohemian Rhapsody / Queen").
    must_try = max(1, sum(1 for q in ordered if q.weight >= 0.9))

    def done(i: int) -> bool:
        b = best()
        return i >= must_try and bool(b and b.score >= good_enough)

    finished = False
    for country in countries:
        for i, q in enumerate(ordered, 1):
            try:
                consider(sources.itunes_search(q, country))
            except Exception as e:
                log(f"  iTunes検索エラー ({q}): {e}")
            if done(i):
                finished = True
                break
        if finished:
            break

    b = best()
    if use_musicbrainz and (b is None or b.score < good_enough):
        for q in [q for q in ordered if q.artist][:3] or ordered[:1]:
            try:
                consider(sources.musicbrainz_search(q))
            except Exception as e:
                log(f"  MusicBrainz検索エラー ({q}): {e}")

    _popularity_bonus(pool)
    ranked = sorted(pool.values(), key=lambda m: -m.score)
    return (ranked[0] if ranked else None), ranked
