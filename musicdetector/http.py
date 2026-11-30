"""Tiny HTTP helper on top of urllib (no extra dependencies)."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

from . import __version__

# MusicBrainz asks for a contact in the User-Agent. Set MUSICDETECTOR_CONTACT
# (a URL or e-mail) if you run large batches.
_CONTACT = os.environ.get("MUSICDETECTOR_CONTACT", "https://example.invalid/musicdetector")
USER_AGENT = f"MusicDetector/{__version__} ( {_CONTACT} )"
TIMEOUT = 20

_last_call: dict[str, float] = {}
_lock = threading.Lock()  # the GUI calls from several threads


def _throttle(host: str, min_interval: float) -> None:
    if min_interval <= 0:
        return
    with _lock:
        now = time.monotonic()
        slot = max(now, _last_call.get(host, 0.0) + min_interval)
        _last_call[host] = slot
    if slot > now:
        time.sleep(slot - now)


def get(url: str, params: Optional[dict] = None, *, min_interval: float = 0.0,
        retries: int = 3) -> Optional[bytes]:
    """GET a URL. Returns body bytes, or None on 404. Raises on other errors."""
    if params:
        url = url + ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
    host = urllib.parse.urlparse(url).netloc
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    for attempt in range(retries + 1):
        _throttle(host, min_interval)
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                # rate limited (iTunes ~20 req/min, MusicBrainz 1 req/s): back off
                try:
                    wait = float(e.headers.get("Retry-After") or 0)
                except ValueError:
                    wait = 0
                if e.code in (429, 503):
                    wait = max(wait, 4.0 * 2 ** attempt)  # 4, 8, 16 s
                time.sleep(min(max(wait, 1.5 * (attempt + 1)), 60))
                continue
            raise
        except (urllib.error.URLError, TimeoutError):
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return None


def get_json(url: str, params: Optional[dict] = None, **kw):
    body = get(url, params, **kw)
    if body is None:
        return None
    return json.loads(body.decode("utf-8"))
