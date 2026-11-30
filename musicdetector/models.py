from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Query:
    """A guess of (artist, title) to search for."""

    title: str
    artist: Optional[str] = None
    source: str = ""  # where the guess came from: tags / filename / fingerprint ...
    weight: float = 1.0  # trust in the guess (tags > filename)

    def key(self) -> tuple:
        return ((self.artist or "").lower(), self.title.lower())

    def __str__(self) -> str:
        return f"{self.artist} - {self.title}" if self.artist else self.title


@dataclass
class LocalInfo:
    path: str
    format: Optional[str]  # mp3 / flac / mp4 / ogg / opus / None (unsupported)
    duration: Optional[float]
    tags: dict = field(default_factory=dict)  # title, artist, album, ...
    has_cover: bool = False
    has_lyrics: bool = False
    error: Optional[str] = None


@dataclass
class Match:
    title: str
    artist: str
    album: Optional[str] = None
    album_artist: Optional[str] = None
    track_number: Optional[int] = None
    track_total: Optional[int] = None
    disc_number: Optional[int] = None
    disc_total: Optional[int] = None
    year: Optional[str] = None
    genre: Optional[str] = None
    duration: Optional[float] = None
    cover_url: Optional[str] = None
    cover_fallback_urls: list = field(default_factory=list)
    source: str = ""
    source_id: str = ""
    score: float = 0.0
    matched_query: Optional[Query] = None

    def tag_dict(self) -> dict:
        return {
            "title": self.title,
            "artist": self.artist,
            "album": self.album,
            "album_artist": self.album_artist,
            "track_number": self.track_number,
            "track_total": self.track_total,
            "disc_number": self.disc_number,
            "disc_total": self.disc_total,
            "year": self.year,
            "genre": self.genre,
        }


@dataclass
class Lyrics:
    plain: Optional[str]
    synced: Optional[str]  # LRC format text
    source: str = "lrclib"
    instrumental: bool = False
