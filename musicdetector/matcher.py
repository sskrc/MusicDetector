"""Search the sources with every guess and pick the most plausible result."""

from __future__ import annotations

from typing import Callable, Optional

from . import sources
from .models import Match, Query
import re

from .textutil import artist_similarity, norm, similarity, title_similarity, variant_words_in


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


_COMPILATION_RE = re.compile(
    r"(?i)greatest hits|best of|the best|collection|nominees|grammy|now that'?s|hits\b|"
    r"anthology|essentials|playlist|ベスト|コレクション|オムニバス|\bbest\b")


def score(m: Match, q: Query, duration: Optional[float], raw_text: str, rank: int = 0,
          album_hint: str = "") -> float:
    ts = title_similarity(q.title, m.title)
    ds = _duration_score(duration, m.duration)
    if q.artist:
        a = artist_similarity(q.artist, m.artist)
        parts = [(ts, 0.55), (a, 0.30)]
    else:
        # title-only guess: does the result's artist appear anywhere in the raw name?
        a = 1.0 if norm(m.artist) and norm(m.artist) in norm(raw_text) else 0.0
        if a == 0.0:
            # maybe the guess is "Artist Title" glued together
            ts = max(ts, title_similarity(q.title, f"{m.artist} {m.title}"))
        parts = [(ts, 0.62), (a, 0.23)]
    if ds is not None:
        parts.append((ds, 0.15))
    total_w = sum(w for _, w in parts)
    s = sum(v * w for v, w in parts) / total_w
    if ds is None:
        s *= 0.95  # penalty for not being able to confirm by length
    # live / remix / karaoke etc. that the user did not ask for
    extra = variant_words_in(m.title) - variant_words_in(raw_text)
    if extra:
        s -= 0.12
    elif m.album and variant_words_in(m.album) - variant_words_in(raw_text):
        s -= 0.08  # e.g. a cover / karaoke / music-box album
    if m.album and album_hint and similarity(m.album, album_hint) >= 0.85:
        s += 0.05  # Artist/Album/track.mp3 folder layout agrees
    elif (m.album_artist or "").lower() == "various artists" or             (m.album and _COMPILATION_RE.search(m.album)):
        s -= 0.03  # prefer the original album over compilations
    # sources list popular results first; use that as a tie-breaker
    s += max(0.0, 0.03 - 0.005 * rank)
    if ts < 0.5:
        s = min(s, ts + 0.15)  # a wrong title can't be rescued by artist/duration
    return max(0.0, min(1.0, s * (0.85 + 0.15 * q.weight)))


def find_best(queries: list[Query], duration: Optional[float], raw_text: str, *,
              countries: list[str], use_musicbrainz: bool = True,
              good_enough: float = 0.88, album_hint: str = "", log: Callable[[str], None] = lambda s: None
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

    ordered = sorted(queries, key=lambda q: -q.weight)
    for country in countries:
        for q in ordered[:6]:
            try:
                consider(sources.itunes_search(q, country))
            except Exception as e:
                log(f"  iTunes検索エラー ({q}): {e}")
            b = best()
            if b and b.score >= good_enough:
                break
        b = best()
        if b and b.score >= good_enough:
            break

    b = best()
    if use_musicbrainz and (b is None or b.score < good_enough):
        for q in [q for q in ordered if q.artist][:3] or ordered[:1]:
            try:
                consider(sources.musicbrainz_search(q))
            except Exception as e:
                log(f"  MusicBrainz検索エラー ({q}): {e}")

    ranked = sorted(pool.values(), key=lambda m: -m.score)
    return (ranked[0] if ranked else None), ranked
