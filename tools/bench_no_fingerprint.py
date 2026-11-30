"""How well does identification work WITHOUT audio fingerprinting?

Only the file name (+ duration) is used; existing tags are hidden. Nothing is written.

    python tools/bench_no_fingerprint.py [real_music_dir ...] > result.json
"""

from __future__ import annotations

import json
import os
import sys
import time

from musicdetector import core, http, sources
from musicdetector.local import iter_audio_files, read_local
from musicdetector.models import LocalInfo
from musicdetector.textutil import artist_similarity, title_similarity

sources.acoustid_available = lambda: False  # fingerprint OFF

SONGS = [  # (artist, title, japanese?)
    ("YOASOBI", "夜に駆ける", 1), ("米津玄師", "Lemon", 1), ("Official髭男dism", "Pretender", 1),
    ("あいみょん", "マリーゴールド", 1), ("King Gnu", "白日", 1), ("Ado", "うっせぇわ", 1),
    ("back number", "高嶺の花子さん", 1), ("Mrs. GREEN APPLE", "ケセラセラ", 1),
    ("優里", "ドライフラワー", 1), ("LiSA", "紅蓮華", 1), ("RADWIMPS", "前前前世", 1),
    ("ヨルシカ", "だから僕は音楽を辞めた", 1), ("Vaundy", "怪獣の花唄", 1), ("藤井風", "死ぬのがいいわ", 1),
    ("スピッツ", "チェリー", 1), ("サザンオールスターズ", "TSUNAMI", 1), ("宇多田ヒカル", "First Love", 1),
    ("Creepy Nuts", "Bling-Bang-Bang-Born", 1), ("DECO*27", "ヴァンパイア", 1),
    ("美空ひばり", "川の流れのように", 1),
    ("Queen", "Bohemian Rhapsody", 0), ("The Weeknd", "Blinding Lights", 0),
    ("Ed Sheeran", "Shape of You", 0), ("Taylor Swift", "Anti-Hero", 0),
    ("Billie Eilish", "bad guy", 0), ("Oasis", "Wonderwall", 0), ("Coldplay", "Viva la Vida", 0),
    ("Adele", "Hello", 0), ("Nirvana", "Smells Like Teen Spirit", 0),
    ("NewJeans", "Ditto", 0), ("BTS", "Dynamite", 0), ("Daft Punk", "Get Lucky", 0),
]


def names_for(artist, title, jp):
    yt = (f"{artist}「{title}」Official Music Video [dQw4w9WgXcQ]" if jp
          else f"{artist} - {title} (Official Music Video) [dQw4w9WgXcQ]")
    return {
        "Artist - Title": f"{artist} - {title}",
        "Title / Artist": f"{title} ／ {artist}" if jp else f"{title} ⧸ {artist}",  # yt-dlp writes ⧸
        "YouTube風": yt,
        "曲名だけ": f"01 {title}",
    }


def true_duration(artist, title):
    """Duration of a real release, from LRCLIB (independent of iTunes)."""
    try:
        res = http.get_json("https://lrclib.net/api/search",
                            {"track_name": title, "artist_name": artist}) or []
    except Exception:
        return None
    for r in res:
        if title_similarity(title, r.get("trackName", "")) > 0.9 and \
                artist_similarity(artist, r.get("artistName", "")) > 0.8 and r.get("duration"):
            return float(r["duration"])
    return None


def correct(m, artist, title):
    return bool(m) and title_similarity(title, m.title) >= 0.8 and \
        artist_similarity(artist, m.artist) >= 0.75


def run_case(name, duration, artist, title, opts, errors):
    info = LocalInfo(path=f"C:/{name}.mp3", format="mp3", duration=duration, tags={})
    a = core.identify(info.path, opts, info=info, log=errors.append)
    m = a.best
    rank = next((i for i, c in enumerate(a.ranked) if correct(c, artist, title)), None)
    if m is None:
        status = "未検出"
    elif m.score < 0.72:
        status = "一致度不足"
    elif not a.artist_confirmed(m):
        status = "要確認"
    else:
        status = "一致"
    return {"name": name, "truth": f"{artist} - {title}", "status": status,
            "top": f"{m.artist} - {m.title} [{m.album}]" if m else None,
            "score": round(m.score, 3) if m else None,
            "top_correct": correct(m, artist, title), "correct_rank": rank,
            "duration": duration}


def main():
    opts = core.Options()
    out = []
    errors: list[str] = []
    t0 = time.time()
    cases = []
    for artist, title, jp in SONGS:
        d = true_duration(artist, title)
        for pattern, name in names_for(artist, title, jp).items():
            cases.append(("有名曲", pattern, name, d, artist, title))
    for p in iter_audio_files(sys.argv[1:], recursive=True):
        info = read_local(p)
        t = info.tags
        if info.error or not (t.get("artist") and t.get("title")):
            continue
        stem = os.path.splitext(os.path.basename(p))[0]
        cases.append(("手持ちの曲", "元のファイル名", stem, info.duration, t["artist"], t["title"]))
        cases.append(("手持ちの曲", "Artist - Title", f"{t['artist']} - {t['title']}",
                      info.duration, t["artist"], t["title"]))
    for i, (group, pattern, name, d, artist, title) in enumerate(cases, 1):
        r = run_case(name, d, artist, title, opts, errors)
        r.update(group=group, pattern=pattern)
        out.append(r)
        print(f"[{i}/{len(cases)}] {pattern:14} {r['status']:6} "
              f"{'OK ' if r['top_correct'] else 'NG '} {name} -> {r['top']}",
              file=sys.stderr, flush=True)
    print(json.dumps({"elapsed_sec": round(time.time() - t0), "errors": errors,
                      "results": out}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
