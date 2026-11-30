"""Read what the file itself already knows: format, duration, existing tags."""

from __future__ import annotations

import os

import mutagen
from mutagen.flac import FLAC
from mutagen.id3 import ID3FileType
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from .models import LocalInfo

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".mp4", ".aac", ".alac", ".ogg", ".oga", ".opus",
              ".wav", ".wma", ".webm", ".mka", ".aiff", ".aif"}
SUPPORTED_FORMATS = {"mp3", "flac", "mp4", "ogg", "opus"}


def _first(v):
    if v is None:
        return None
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def detect_format(f) -> str | None:
    if isinstance(f, ID3FileType):
        return "mp3"
    if isinstance(f, FLAC):
        return "flac"
    if isinstance(f, MP4):
        return "mp4"
    if isinstance(f, OggOpus):
        return "opus"
    if isinstance(f, OggVorbis):
        return "ogg"
    return None


def read_local(path: str) -> LocalInfo:
    info = LocalInfo(path=path, format=None, duration=None)
    try:
        f = mutagen.File(path)
    except Exception as e:  # corrupt / unreadable
        info.error = f"読み込み失敗: {e}"
        return info
    if f is None:
        info.error = f"未対応の形式です ({os.path.splitext(path)[1]})"
        return info

    info.format = detect_format(f)
    if getattr(f, "info", None) is not None:
        info.duration = getattr(f.info, "length", None) or None
    if info.format is None:
        info.error = f"タグ書き込み未対応の形式です ({type(f).__name__})"
        return info

    tags = f.tags
    t: dict = {}
    if tags is not None:
        if info.format == "mp3":
            t["title"] = _first(tags.get("TIT2"))
            t["artist"] = _first(tags.get("TPE1"))
            t["album"] = _first(tags.get("TALB"))
            t["album_artist"] = _first(tags.get("TPE2"))
            t["year"] = _first(tags.get("TDRC"))
            t["genre"] = _first(tags.get("TCON"))
            t["track"] = _first(tags.get("TRCK"))
            info.has_cover = bool(tags.getall("APIC"))
            info.has_lyrics = any(str(x.text).strip() for x in tags.getall("USLT"))
        elif info.format == "mp4":
            t["title"] = _first(tags.get("\xa9nam"))
            t["artist"] = _first(tags.get("\xa9ART"))
            t["album"] = _first(tags.get("\xa9alb"))
            t["album_artist"] = _first(tags.get("aART"))
            t["year"] = _first(tags.get("\xa9day"))
            t["genre"] = _first(tags.get("\xa9gen"))
            trkn = tags.get("trkn")
            t["track"] = str(trkn[0][0]) if trkn and trkn[0][0] else None
            info.has_cover = bool(tags.get("covr"))
            info.has_lyrics = bool(_first(tags.get("\xa9lyr")))
        else:  # vorbis comments (flac / ogg / opus)
            t["title"] = _first(tags.get("title"))
            t["artist"] = _first(tags.get("artist"))
            t["album"] = _first(tags.get("album"))
            t["album_artist"] = _first(tags.get("albumartist"))
            t["year"] = _first(tags.get("date"))
            t["genre"] = _first(tags.get("genre"))
            t["track"] = _first(tags.get("tracknumber"))
            info.has_lyrics = bool(_first(tags.get("lyrics")) or _first(tags.get("unsyncedlyrics")))
            if info.format == "flac":
                info.has_cover = bool(f.pictures)
            else:
                info.has_cover = bool(tags.get("metadata_block_picture"))
    if info.format == "flac" and not info.has_cover:
        info.has_cover = bool(f.pictures)
    info.tags = {k: v for k, v in t.items() if v}
    return info


def iter_audio_files(paths: list[str], recursive: bool):
    for p in paths:
        if os.path.isdir(p):
            if recursive:
                for root, _dirs, files in os.walk(p):
                    for name in sorted(files):
                        if os.path.splitext(name)[1].lower() in AUDIO_EXTS:
                            yield os.path.join(root, name)
            else:
                for name in sorted(os.listdir(p)):
                    full = os.path.join(p, name)
                    if os.path.isfile(full) and os.path.splitext(name)[1].lower() in AUDIO_EXTS:
                        yield full
        else:
            yield p
