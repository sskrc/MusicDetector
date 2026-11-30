"""Write tags, cover art and lyrics into each container format."""

from __future__ import annotations

import base64
import re
from typing import Optional

import mutagen
from mutagen.flac import FLAC, Picture
from mutagen.id3 import (APIC, ID3, TALB, TCON, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, USLT,
                         ID3NoHeaderError)
from mutagen.mp4 import MP4, MP4Cover

from .models import Lyrics

FIELDS = ["title", "artist", "album", "album_artist", "track_number", "track_total",
          "disc_number", "disc_total", "year", "genre"]


def lrc_to_plain(lrc: str) -> str:
    lines = [re.sub(r"^(\[[^\]]*\])+", "", ln).strip() for ln in lrc.splitlines()]
    return "\n".join(lines).strip()


def plan_changes(current: dict, new: dict, force: bool) -> dict:
    """Which fields to write: only empty ones unless force."""
    out = {}
    cur_track = current.get("track")
    for k in FIELDS:
        v = new.get(k)
        if v in (None, ""):
            continue
        if k == "track_number" and cur_track and not force:
            continue
        if k in ("track_total", "disc_number", "disc_total") and not force and cur_track:
            continue
        if current.get(k) and not force:
            continue
        out[k] = v
    return out


def _pair(n, total) -> str:
    return f"{n}/{total}" if n and total else str(n)


def write(path: str, fmt: str, fields: dict, cover: Optional[tuple[bytes, str]],
          lyrics_text: Optional[str]) -> None:
    if fmt == "mp3":
        _write_id3(path, fields, cover, lyrics_text)
    elif fmt == "mp4":
        _write_mp4(path, fields, cover, lyrics_text)
    elif fmt in ("flac", "ogg", "opus"):
        _write_vorbis(path, fmt, fields, cover, lyrics_text)
    else:
        raise ValueError(f"unsupported format: {fmt}")


def _write_id3(path, fields, cover, lyrics_text):
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    simple = {"title": TIT2, "artist": TPE1, "album": TALB, "album_artist": TPE2,
              "genre": TCON}
    for k, cls in simple.items():
        if k in fields:
            tags.setall(cls.__name__, [cls(encoding=3, text=str(fields[k]))])
    if "year" in fields:
        tags.setall("TDRC", [TDRC(encoding=3, text=str(fields["year"]))])
    if "track_number" in fields:
        tags.setall("TRCK", [TRCK(encoding=3, text=_pair(fields["track_number"],
                                                         fields.get("track_total")))])
    if "disc_number" in fields:
        tags.setall("TPOS", [TPOS(encoding=3, text=_pair(fields["disc_number"],
                                                         fields.get("disc_total")))])
    if cover:
        tags.setall("APIC", [APIC(encoding=3, mime=cover[1], type=3, desc="Cover",
                                  data=cover[0])])
    if lyrics_text:
        tags.setall("USLT", [USLT(encoding=3, lang="jpn", desc="", text=lyrics_text)])
    # v2.3 is what Windows Explorer and most car stereos read reliably
    # (update_to_v23 turns TDRC into TYER etc.)
    tags.update_to_v23()
    tags.save(path, v2_version=3)


def _write_mp4(path, fields, cover, lyrics_text):
    f = MP4(path)
    if f.tags is None:
        f.add_tags()
    t = f.tags
    simple = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb",
              "album_artist": "aART", "year": "\xa9day", "genre": "\xa9gen"}
    for k, atom in simple.items():
        if k in fields:
            t[atom] = [str(fields[k])]
    if "track_number" in fields:
        t["trkn"] = [(int(fields["track_number"]), int(fields.get("track_total") or 0))]
    if "disc_number" in fields:
        t["disk"] = [(int(fields["disc_number"]), int(fields.get("disc_total") or 0))]
    if cover:
        fmt = MP4Cover.FORMAT_PNG if cover[1] == "image/png" else MP4Cover.FORMAT_JPEG
        t["covr"] = [MP4Cover(cover[0], imageformat=fmt)]
    if lyrics_text:
        t["\xa9lyr"] = [lyrics_text]
    f.save()


def _write_vorbis(path, fmt, fields, cover, lyrics_text):
    f = mutagen.File(path)
    if f.tags is None:
        f.add_tags()
    t = f.tags
    simple = {"title": "title", "artist": "artist", "album": "album",
              "album_artist": "albumartist", "year": "date", "genre": "genre",
              "track_number": "tracknumber", "track_total": "tracktotal",
              "disc_number": "discnumber", "disc_total": "disctotal"}
    for k, key in simple.items():
        if k in fields:
            t[key] = [str(fields[k])]
    if lyrics_text:
        t["lyrics"] = [lyrics_text]
    if cover:
        pic = Picture()
        pic.type = 3
        pic.mime = cover[1]
        pic.desc = "Cover"
        pic.data = cover[0]
        if fmt == "flac":
            assert isinstance(f, FLAC)
            f.clear_pictures()
            f.add_picture(pic)
        else:
            t["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
    f.save()


def choose_lyrics_text(ly: Lyrics, embed_synced: bool) -> Optional[str]:
    if ly.instrumental and not (ly.plain or ly.synced):
        return None
    if embed_synced and ly.synced:
        return ly.synced
    if ly.plain:
        return ly.plain
    if ly.synced:
        return lrc_to_plain(ly.synced)
    return None
