"""Text normalisation and fuzzy comparison helpers."""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

_BRACKETS = r"\(\)\[\]（）［］【】〔〕〈〉《》「」『』{}"
_PAREN_RE = re.compile(r"[\(\[（［【〔〈《{][^\(\)\[\]（）［］【】〔〕〈〉《》{}]*[\)\]）］】〕〉》}]")
_FEAT_RE = re.compile(r"\s*[\(\[]?\s*(?:feat\.?|ft\.?|featuring|with)\s+[^\)\]]*[\)\]]?", re.I)
_PUNCT_RE = re.compile(r"[\s\W_]+", re.UNICODE)

# Words that mark a different *version* of a song.
VARIANT_WORDS = [
    "live", "remix", "instrumental", "inst", "karaoke", "off vocal", "acoustic", "cover",
    "tv size", "tv ver", "short ver", "demo", "piano", "orchestra", "ライブ",
    "カラオケ", "インスト", "弾き語り", "english ver", "self cover", "8bit", "オルゴール",
    "music box", "tribute", "カバー", "歌ってみた", "lullaby", "α波", "covered by", "cover ver",
    "ピアノ", "bgm", "初音ミク ver", "ミクver", "nightcore", "sped up", "slowed", "lofi", "lo-fi",
    "opening full", "8-bit",
]


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s)


def norm(s: str | None) -> str:
    """Aggressive normalisation for comparison (case/width/punctuation-insensitive)."""
    if not s:
        return ""
    s = nfkc(s).lower()
    s = s.replace("&", "and")
    return _PUNCT_RE.sub("", s)


def strip_parens(s: str) -> str:
    prev = None
    while prev != s:
        prev = s
        s = _PAREN_RE.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_feat(s: str) -> str:
    return _FEAT_RE.sub("", s).strip()


def similarity(a: str | None, b: str | None) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    r = SequenceMatcher(None, a, b).ratio()
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 2 and short in long_:
        # containment counts in proportion to how much of the longer text it covers
        # ("Queen" inside "White Queen (As It Began)" must not look like a match)
        r = max(r, 0.5 + 0.5 * len(short) / len(long_))
    return r


def title_similarity(query: str, result: str) -> float:
    """Compare titles, also trying without bracketed suffixes and feat. credits."""
    cands_q = {query, strip_parens(query), strip_feat(query)}
    cands_r = {result, strip_parens(result), strip_feat(result)}
    return max(similarity(q, r) for q in cands_q if q for r in cands_r if r)


def split_artists(s: str) -> list[str]:
    parts = re.split(r"\s*(?:,|、|&|＆|×|x(?=\s)|/|／|feat\.?|ft\.?|featuring|with|and)\s*",
                     nfkc(s), flags=re.I)
    return [p for p in (x.strip() for x in parts) if p]


def artist_similarity(query: str, result: str) -> float:
    best = similarity(query, result)
    qs, rs = split_artists(query), split_artists(result)
    for q in qs:
        for r in rs:
            # a matching main artist is good, but not as good as the full credit
            best = max(best, similarity(q, r) * (0.95 if len(qs) + len(rs) > 2 else 1.0))
    return best


def variant_words_in(s: str) -> set[str]:
    low = nfkc(s).lower()
    return {w for w in VARIANT_WORDS if re.search(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", low)
            or (w == "cover" and re.search(r"\dcover|cover(?:ed)?\b", low))}
