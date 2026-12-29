"""Tracks, lyrics sources (sidecar .lrc, embedded tags, cache, LRCLIB) and tag embedding."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from . import __version__, net
from .lrc import _STAMP, parse_lrc
from .util import cache_dir, log

LRCLIB_URL = os.environ.get("LRCLIB_URL", "https://lrclib.net").rstrip("/")  # app.py may override from config
USER_AGENT = f"lyricam/{__version__} (https://github.com/ - personal project)"
CACHE_VERSION = "v2"              # bump to invalidate old "not found" entries
NEGATIVE_TTL = 3 * 24 * 3600      # remember "not found" for 3 days
MAX_DURATION_DIFF = 5             # seconds; reject search hits that differ more than this


@dataclass(frozen=True)
class Track:
    artists: tuple[str, ...]
    title: str
    album: str
    duration: int = field(compare=False)   # seconds, 0 if unknown; not part of the identity
    url: str
    album_artists: tuple[str, ...] = ()

    @property
    def artist(self) -> str:
        return ", ".join(self.artists)

    @property
    def local_path(self) -> Path | None:
        if not self.url.startswith("file://"):
            return None
        parsed = urlparse(self.url)
        path = parsed.path
        if parsed.netloc and parsed.netloc != "localhost":
            path = "//" + parsed.netloc + path      # UNC share
        return Path(url2pathname(path))             # also turns /D:/Music/a%20b.mp3 into D:\Music\a b.mp3

    @classmethod
    def from_metadata(cls, meta: dict) -> Track | None:
        def val(key: str, default=""):
            v = meta.get(key)
            return default if v is None else v.value

        def names(v) -> tuple[str, ...]:
            if isinstance(v, (list, tuple)):
                return tuple(str(x) for x in v if x)
            return (str(v),) if v else ()

        title = val("xesam:title")
        if not title:
            return None
        length_us = int(val("mpris:length", 0) or 0)
        return cls(
            artists=names(val("xesam:artist", [])),
            title=str(title),
            album=str(val("xesam:album")),
            duration=round(length_us / 1_000_000),
            url=str(val("xesam:url")),
            album_artists=names(val("xesam:albumArtist", [])),
        )


# --------------------------------------------------------------------------- #
# LRCLIB
# --------------------------------------------------------------------------- #

_ARTIST_SPLIT = re.compile(r"\s*(?:,|;|/|&|\bfeat\.?|\bft\.?|\bfeaturing\b|\s+x\s+)\s*", re.IGNORECASE)
_TITLE_NOISE = re.compile(r"\s*[\(\[][^)\]]*[\)\]]|\s+-\s+.*$")  # "(feat. X)", "[Remastered]", " - 2011 Mix"


def _norm(s: str) -> str:
    return re.sub(r"\W+", "", s.casefold())


def artist_candidates(track: Track, limit: int = 5) -> list[str]:
    """Names worth trying: the full credit, each credited artist, each name inside a joined tag."""
    out: list[str] = []

    def add(name: str) -> None:
        name = name.strip()
        if name and name.casefold() not in {o.casefold() for o in out}:
            out.append(name)

    add(", ".join(track.artists))
    for a in track.artists:
        add(a)
        for part in _ARTIST_SPLIT.split(a):
            add(part)
    for a in track.album_artists:
        add(a)
    return out[:limit]


def title_variants(title: str) -> list[str]:
    cleaned = _TITLE_NOISE.sub("", title).strip()
    return [title] + ([cleaned] if cleaned and cleaned != title else [])


def _title_match(candidate: str, wanted: set[str]) -> bool:
    for w in wanted:
        short, long_ = sorted((candidate, w), key=len)
        if short and (short == long_ or (len(short) >= 4 and short in long_)):
            return True
    return False


def _http_json(path: str, params: dict, timeout: float = 10, retries: int = 3):
    """GET JSON from LRCLIB. 400/404 -> None; 5xx/429/network errors are retried, then raised."""
    url = f"{LRCLIB_URL}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    last: Exception | None = None
    for attempt in range(retries):
        try:
            with net.urlopen(req, timeout=timeout) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):
                return None
            if exc.code < 500 and exc.code != 429:
                raise
            last = exc
        except OSError as exc:  # URLError, timeouts, resets and SOCKS errors are all OSErrors
            last = exc
        log(f"{path}: {last!r} (attempt {attempt + 1}/{retries})")
        if attempt < retries - 1:
            time.sleep(1.5 * (attempt + 1))
    assert last is not None
    raise last


def fetch_lrclib(track: Track) -> str | None:
    """Return synced LRC text, or None if LRCLIB has nothing. Network errors propagate."""
    artists = artist_candidates(track)
    titles = title_variants(track.title)

    # 1) exact lookups, one per artist spelling
    for artist in artists[:3]:
        params = {"track_name": track.title, "artist_name": artist}
        if track.album:
            params["album_name"] = track.album
        if track.duration:
            params["duration"] = track.duration
        hit = _http_json("/api/get", params)
        if hit and hit.get("syncedLyrics"):
            log(f"exact match with artist={artist!r}")
            return hit["syncedLyrics"]

    # 2) fuzzy search; keep only hits whose title and length fit this track
    lead = _ARTIST_SPLIT.split(track.artists[0])[0].strip() if track.artists else ""
    queries = [{"q": f"{lead} {t}".strip()} for t in titles] + [{"track_name": titles[-1]}]
    wanted = {_norm(t) for t in titles}
    artist_keys = [_norm(a) for a in artists]

    best: tuple[tuple[bool, int], str] | None = None
    for params in queries:
        for r in _http_json("/api/search", params) or []:
            if not r.get("syncedLyrics") or not _title_match(_norm(r.get("trackName") or ""), wanted):
                continue
            diff = abs((r.get("duration") or 0) - track.duration) if track.duration else 0
            if track.duration and diff > MAX_DURATION_DIFF:
                continue
            found = _norm(r.get("artistName") or "")
            artist_ok = any(k and found and (k in found or found in k) for k in artist_keys)
            if not artist_ok and not (track.duration and diff <= 2):
                continue  # unknown artist: only trust a near-identical length
            score = (not artist_ok, diff)
            if best is None or score < best[0]:
                best = (score, r["syncedLyrics"])
        if best and not best[0][0]:
            break  # artist and title both match
    if best:
        log("fuzzy search match")
    return best[1] if best else None



def _lyrics_values(audio) -> list[str]:
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4

    tags = audio.tags
    if tags is None:
        return []
    if isinstance(tags, ID3):
        return [str(f.text) for f in tags.getall("USLT")]
    if isinstance(audio, MP4):
        return [str(v) for v in audio.get("\xa9lyr", [])]
    return [str(v) for v in audio.get("LYRICS", [])]  # Vorbis comments: FLAC, Ogg, Opus


def _set_lyrics(audio, lrc: str) -> None:
    from mutagen.id3 import ID3, USLT
    from mutagen.mp4 import MP4

    if audio.tags is None:
        audio.add_tags()
    if isinstance(audio.tags, ID3):
        audio.tags.delall("USLT")
        audio.tags.add(USLT(encoding=3, lang="eng", desc="", text=lrc))
    elif isinstance(audio, MP4):
        audio["\xa9lyr"] = [lrc]
    else:
        audio["LYRICS"] = [lrc]


def read_embedded_lrc(path: Path) -> str | None:
    try:
        import mutagen
    except ImportError:
        return None
    try:
        audio = mutagen.File(path)
        for text in _lyrics_values(audio) if audio is not None else []:
            if _STAMP.search(text):
                return text
    except Exception as exc:
        log(f"reading tags of {path.name} failed: {exc!r}")
    return None


def embed_lyrics(path: Path, lrc: str, overwrite: bool = False) -> bool:
    """Write LRC text into the file's lyrics tag; True if the file changed.

    The tags are written to a copy that then replaces the original (atomic rename), so a
    player that currently has the file open keeps reading the old, intact version.
    """
    import mutagen
    from mutagen.id3 import ID3

    audio = mutagen.File(path)
    if audio is None:
        raise ValueError("unsupported audio format")
    existing = _lyrics_values(audio)
    if lrc.strip() in (e.strip() for e in existing):
        return False
    if not overwrite and any(_STAMP.search(e) for e in existing):
        return False  # already has different synced lyrics; don't clobber them

    tmp = path.with_name(f".{path.stem}.lyric-overlay{path.suffix}")
    try:
        shutil.copyfile(path, tmp)
        shutil.copymode(path, tmp)
        copy = mutagen.File(tmp)
        _set_lyrics(copy, lrc)
        if isinstance(copy.tags, ID3):
            ver = copy.tags.version[1]
            copy.save(v2_version=ver if ver in (3, 4) else 4)
        else:
            copy.save()
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return True



def _cache_file(track: Track) -> Path:
    key = "\0".join((CACHE_VERSION, track.artist, track.title, track.album, str(track.duration)))
    return cache_dir() / f"{hashlib.sha1(key.encode()).hexdigest()}.json"


def load_lyrics(track: Track) -> tuple[list[tuple[float, str]] | None, str, str | None]:
    """Blocking. Returns (parsed lines or None, source name, raw LRC text or None).

    Raises on network errors so the caller can retry.
    """
    path = track.local_path
    if path is not None:
        sidecar = path.with_suffix(".lrc")
        if sidecar.is_file():
            raw = sidecar.read_text(encoding="utf-8-sig", errors="replace")
            lines = parse_lrc(raw)
            if lines:
                return lines, "sidecar", raw
        raw = read_embedded_lrc(path)
        if raw:
            lines = parse_lrc(raw)
            if lines:
                return lines, "embedded", raw

    cache = _cache_file(track)
    try:
        cached = json.loads(cache.read_text())
        if cached.get("synced"):
            lines = parse_lrc(cached["synced"])
            if lines:
                return lines, "cache", cached["synced"]
        elif time.time() - cached.get("t", 0) < NEGATIVE_TTL:
            return None, "cache (not found)", None
    except (OSError, ValueError):
        pass

    synced = fetch_lrclib(track)
    cache_dir().mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"t": time.time(), "synced": synced}))
    lines = parse_lrc(synced) if synced else []
    return (lines or None), "lrclib", (synced if lines else None)

