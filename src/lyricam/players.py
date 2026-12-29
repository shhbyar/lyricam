"""Now-playing sources: MPRIS (Linux), Windows media sessions (SMTC) and AIMP's Remote API."""

from __future__ import annotations

import asyncio
import os
import struct
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import PureWindowsPath

from .lyrics import Track, embed_lyrics, load_lyrics
from .util import log

STALE_GRACE = 3.0                 # seconds to keep using the last good MPRIS reading
MPRIS_PREFIX = "org.mpris.MediaPlayer2."
PLAYER_IFACE = "org.mpris.MediaPlayer2.Player"
SMTC_PLAYING = 4                  # GlobalSystemMediaTransportControlsSessionPlaybackStatus.Playing
AIMP_REMOTE_CLASS = "AIMP2_RemoteInfo"        # window class AIMP's Remote API listens on
WM_AIMP_PROPERTY = 0x0400 + 0x77              # WM_USER + 0x77
AIMP_RA_PROPVALUE_GET = 0
AIMP_RA_PROPERTY_PLAYER_POSITION = 0x20       # reply: position in milliseconds
SMTO_ABORTIFHUNG = 0x0002
FILE_MAP_READ = 0x0004
AIMP_MAP_SIZE = 2048                          # AIMPRemoteAccessMapFileSize


@dataclass
class Snapshot:
    track: Track | None = None
    lines: list[tuple[float, str]] | None = None
    position: float = 0.0
    playing: bool = False
    status: str = ""


class Poller:
    def __init__(self, emit, player_filter: str | None = None, interval: float = 0.2,
                 embed: bool = False, embed_overwrite: bool = False, aimp: bool = False):
        self.emit = emit
        self.aimp = aimp
        self.player_filter = player_filter.lower() if player_filter else None
        self.interval = interval
        self.embed = embed
        self.embed_overwrite = embed_overwrite
        self.track: Track | None = None
        self.lines: list[tuple[float, str]] | None = None
        self.status = ""
        self.status_until = 0.0

    def _flash(self, msg: str, seconds: float = 4.0) -> None:
        self.status = msg
        self.status_until = time.monotonic() + seconds

    def _set_track(self, track: Track | None) -> None:
        self.track = track
        self.lines = None
        self.status = ""
        if track:
            log(f"track: {track.artist} - {track.title} ({track.duration}s) {track.url}")
            asyncio.get_running_loop().create_task(self._load(track))

    def _publish(self, track: Track | None, position: float, playing: bool) -> None:
        if track is None:
            if self.track is not None:
                self._set_track(None)
            self.emit(Snapshot())
            return
        if track != self.track:
            self._set_track(track)
        status = self.status if time.monotonic() < self.status_until else ""
        self.emit(Snapshot(self.track, self.lines, position, playing, status))

    async def _load(self, track: Track) -> None:
        for _attempt in range(3):
            try:
                lines, source, raw = await asyncio.to_thread(load_lyrics, track)
            except Exception as exc:  # network trouble: retry a few times
                log(f"lyrics fetch failed: {exc!r}")
                if self.track != track:
                    return
                self._flash("lyrics fetch failed, retrying...", 10)
                await asyncio.sleep(10)
                if self.track != track:
                    return
                continue
            if self.track != track:
                return
            self.lines = lines
            log(f"lyrics from {source}: {len(lines) if lines else 0} lines")
            if not lines:
                self._flash("no synced lyrics found")
            elif self.embed and raw and source != "embedded" and track.local_path:
                try:
                    changed = await asyncio.to_thread(
                        embed_lyrics, track.local_path, raw, self.embed_overwrite)
                    log("embedded lyrics into file" if changed else "file already has lyrics, left alone")
                except Exception as exc:
                    log(f"embedding failed: {exc!r}")
            return
        if self.track == track:
            self._flash("couldn't reach LRCLIB", 8)


class MprisPoller(Poller):
    """Linux: follows MPRIS players over the session D-Bus."""

    async def _read(self, bus, name: str, cache: dict):
        try:
            if name not in cache:
                intro = await bus.introspect(name, "/org/mpris/MediaPlayer2")
                obj = bus.get_proxy_object(name, "/org/mpris/MediaPlayer2", intro)
                cache[name] = obj.get_interface("org.freedesktop.DBus.Properties")
            props = cache[name]
            allp = await asyncio.wait_for(props.call_get_all(PLAYER_IFACE), 2)
            if "Position" in allp:
                pos = allp["Position"].value
            else:
                pos = (await props.call_get(PLAYER_IFACE, "Position")).value
            return {
                "status": allp["PlaybackStatus"].value if "PlaybackStatus" in allp else "Stopped",
                "meta": allp["Metadata"].value if "Metadata" in allp else {},
                "pos": pos / 1_000_000,
            }
        except asyncio.TimeoutError:
            log(f"read {name}: timed out")  # transient; keep the cached proxy
            return None
        except Exception as exc:
            log(f"read {name} failed: {exc!r}")
            cache.pop(name, None)
            return None

    async def run(self) -> None:
        from dbus_fast import BusType
        from dbus_fast.aio import MessageBus

        bus = await MessageBus(bus_type=BusType.SESSION).connect()
        intro = await bus.introspect("org.freedesktop.DBus", "/org/freedesktop/DBus")
        dbus = bus.get_proxy_object(
            "org.freedesktop.DBus", "/org/freedesktop/DBus", intro
        ).get_interface("org.freedesktop.DBus")

        cache: dict = {}
        last_good: dict[str, tuple[dict, float]] = {}
        names: list[str] = []
        current: str | None = None
        tick = 0

        while True:
            if tick % 5 == 0:  # refresh the player list about once a second
                all_names = await dbus.call_list_names()
                names = [
                    n for n in all_names
                    if n.startswith(MPRIS_PREFIX)
                    and (not self.player_filter or self.player_filter in n.lower())
                ]
                for gone in set(cache) - set(names):
                    del cache[gone]
                for gone in set(last_good) - set(names):
                    del last_good[gone]
            tick += 1

            states = {}
            for n in names:
                st = await self._read(bus, n, cache)
                now = time.monotonic()
                if st:
                    last_good[n] = (st, now)
                elif n in last_good and now - last_good[n][1] < STALE_GRACE:
                    old, when = last_good[n]  # a slow reply shouldn't reset the display
                    st = dict(old)
                    if old["status"] == "Playing":
                        st["pos"] = old["pos"] + (now - when)
                if st:
                    states[n] = st

            playing = [n for n, s in states.items() if s["status"] == "Playing"]
            if current not in playing:
                if playing:
                    current = playing[0]
                elif current not in states:
                    current = next(iter(states), None)

            st = states.get(current) if current else None
            if st is None:
                self._publish(None, 0.0, False)
            else:
                self._publish(Track.from_metadata(st["meta"]), st["pos"], st["status"] == "Playing")

            await asyncio.sleep(self.interval)


def smtc_position(position: float, last_updated, now: datetime, playing: bool, rate: float) -> float:
    """SMTC refreshes its timeline only now and then, so carry the position forward to 'now'."""
    if not playing or last_updated is None:
        return position
    if last_updated.tzinfo is None:
        last_updated = last_updated.replace(tzinfo=timezone.utc)
    if last_updated.year < 2000:  # apps that never set it
        return position
    elapsed = (now - last_updated).total_seconds()
    if elapsed < 0 or elapsed > 6 * 3600:
        return position
    return position + elapsed * (rate or 1.0)


_user32 = None


def aimp_position() -> float | None:
    """Playback position (seconds) from AIMP's Remote API; None if AIMP isn't reachable.

    Windows only. Uses SendMessageTimeout so a busy or hung AIMP can't block the poller.
    """
    global _user32
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    if _user32 is None:
        u = ctypes.WinDLL("user32")
        u.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        u.FindWindowW.restype = wintypes.HWND
        u.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        ]
        u.SendMessageTimeoutW.restype = ctypes.c_ssize_t
        _user32 = u

    hwnd = _user32.FindWindowW(AIMP_REMOTE_CLASS, None)
    if not hwnd:
        return None
    result = ctypes.c_size_t(0)
    ok = _user32.SendMessageTimeoutW(
        hwnd, WM_AIMP_PROPERTY, AIMP_RA_PROPERTY_PLAYER_POSITION | AIMP_RA_PROPVALUE_GET, 0,
        SMTO_ABORTIFHUNG, 150, ctypes.pointer(result))
    if not ok or result.value > 0x7FFFFFFF:
        return None
    return result.value / 1000.0


_kernel32 = None
_aimp_warned = False


def read_aimp_block() -> bytes | None:
    """Raw bytes of AIMP's shared-memory track info ("AIMP2_RemoteInfo"); None if AIMP isn't there."""
    global _kernel32
    if sys.platform != "win32":
        return None
    import ctypes
    from ctypes import wintypes

    if _kernel32 is None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenFileMappingW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenFileMappingW.restype = wintypes.HANDLE
        k.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_size_t]
        k.MapViewOfFile.restype = ctypes.c_void_p
        k.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        _kernel32 = k

    handle = _kernel32.OpenFileMappingW(FILE_MAP_READ, False, AIMP_REMOTE_CLASS)
    if not handle:
        return None
    try:
        view = _kernel32.MapViewOfFile(handle, FILE_MAP_READ, 0, 0, AIMP_MAP_SIZE)
        if not view:
            return None
        try:
            return ctypes.string_at(view, AIMP_MAP_SIZE)
        finally:
            _kernel32.UnmapViewOfFile(view)
    finally:
        _kernel32.CloseHandle(handle)


def _pathlike(text: str) -> bool:
    return bool(text) and any(c in text for c in ":\\/")


def parse_aimp_file_info(buf: bytes) -> dict | None:
    """Decode AIMP's track info block: a small header followed by UTF-16 strings.

    Header: the first DWORD is the byte offset where the strings start; the six string lengths
    (in characters, for album, artist, date, file name, genre, title) sit at a fixed place in
    it. SDK headers disagree about packing (lengths at byte 40 or 44), so both are tried and the
    one that yields a believable file name wins.
    """
    if len(buf) < 80:
        return None
    str_off = struct.unpack_from("<I", buf, 0)[0]
    if not 64 <= str_off <= 400:
        return None
    best = None
    for rank, lens_at in enumerate((40, 44)):
        if lens_at + 24 > str_off:
            continue
        lens = struct.unpack_from("<6I", buf, lens_at)
        total = sum(lens)
        end = str_off + 2 * total
        if total == 0 or any(n > 1000 for n in lens) or end > len(buf):
            continue
        parts, pos = [], str_off
        for n in lens:
            parts.append(buf[pos:pos + 2 * n].decode("utf-16-le", "replace"))
            pos += 2 * n
        if any("\x00" in p for p in parts):
            continue
        album, artist, date, filename, genre, title = parts
        if not title and not filename:
            continue
        score = (2 if _pathlike(filename) else 0) + (1 if not any(buf[end:end + 32]) else 0) + (1 if title else 0)
        if best is None or score > best[0]:
            best = (score, dict(album=album, artist=artist, date=date, filename=filename, genre=genre,
                                title=title, duration=struct.unpack_from("<I", buf, 16)[0],
                                track_number=struct.unpack_from("<I", buf, lens_at - 4)[0]))
    return best[1] if best else None


def track_from_aimp(info: dict) -> Track:
    filename = info["filename"]
    url = ""
    if filename and os.path.isfile(filename):  # streams and cue entries have no single local file
        try:
            url = PureWindowsPath(filename).as_uri()
        except ValueError:
            url = ""
    raw = info["duration"]
    seconds = raw // 1000 if raw > 20000 else raw  # milliseconds or seconds, depending on AIMP's version
    if not 1 <= seconds <= 3 * 3600:
        seconds = 0
    artist = info["artist"]
    return Track(
        artists=(artist,) if artist else (),
        title=info["title"] or PureWindowsPath(filename).stem,
        album=info["album"],
        duration=seconds,
        url=url,
    )


def aimp_now() -> tuple[Track, float] | None:
    """(track, position in seconds) straight from AIMP, or None. Doesn't depend on Windows media sessions."""
    global _aimp_warned
    block = read_aimp_block()
    if block is None:
        return None
    info = parse_aimp_file_info(block)
    if info is None:
        if not _aimp_warned:
            log("AIMP's track info has a layout I don't recognise; first bytes: " + block[:96].hex())
            _aimp_warned = True
        return None
    position = aimp_position()
    if position is None:
        return None
    return track_from_aimp(info), position


class SmtcPoller(Poller):
    """Windows: follows the system media sessions (the ones the volume flyout lists)."""

    async def _track_of(self, session) -> Track | None:
        props = await session.try_get_media_properties_async()
        if props is None or not props.title:
            return None
        try:
            tl = session.get_timeline_properties()
            duration = max(round((tl.end_time - tl.start_time).total_seconds()), 0)
        except Exception:
            duration = 0
        artist = props.artist or ""
        album_artist = props.album_artist or ""
        return Track(
            artists=(artist,) if artist else (),
            title=str(props.title),
            album=str(props.album_title or ""),
            duration=duration,
            url="",
            album_artists=(album_artist,) if album_artist else (),
        )

    async def run(self) -> None:
        from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

        manager = await Manager.request_async()
        self._aimp_logged = False
        self._idle_logged = False
        tracks: dict[str, Track | None] = {}
        current: str | None = None
        tick = 0

        while True:
            try:
                sessions = {}
                for sess in manager.get_sessions():
                    app = sess.source_app_user_model_id or ""
                    if not self.player_filter or self.player_filter in app.lower():
                        sessions[app] = sess
                for gone in set(tracks) - set(sessions):
                    del tracks[gone]

                infos = {app: sess.get_playback_info() for app, sess in sessions.items()}
                playing = [a for a, i in infos.items() if int(i.playback_status) == SMTC_PLAYING]
                if current not in playing:
                    if playing:
                        current = playing[0]
                    elif current not in sessions:
                        cur = manager.get_current_session()
                        cur_id = (cur.source_app_user_model_id or "") if cur else None
                        current = cur_id if cur_id in sessions else next(iter(sessions), None)

                remote = None
                if self.aimp or current is None or "aimp" in current.lower():
                    remote = aimp_now()  # AIMP also reports the file path, so .lrc / tag lookups work
                if remote is not None:
                    track, pos = remote
                    if not self._aimp_logged:
                        log("using AIMP's Remote API for track info and position")
                        self._aimp_logged = True
                    self._idle_logged = False
                    self._publish(track, pos, True)
                elif current is None:
                    if not self._idle_logged:
                        log("nothing to follow: no Windows media sessions, and AIMP's Remote API isn't reachable")
                        self._idle_logged = True
                    self._publish(None, 0.0, False)
                else:
                    self._idle_logged = False
                    sess, info = sessions[current], infos[current]
                    if tick % 2 == 0 or current not in tracks:  # metadata about twice a second
                        tracks[current] = await self._track_of(sess)
                    is_playing = int(info.playback_status) == SMTC_PLAYING
                    tl = sess.get_timeline_properties()
                    pos = smtc_position(tl.position.total_seconds(), tl.last_updated_time,
                                        datetime.now(timezone.utc), is_playing, info.playback_rate)
                    if "aimp" in current.lower():  # track info unreadable, but the position is still good
                        position = aimp_position()
                        if position is not None:
                            pos = position
                    self._publish(tracks[current], pos, is_playing)
            except Exception as exc:  # a flaky session shouldn't kill the loop
                log(f"smtc poll failed: {exc!r}")
            tick += 1
            await asyncio.sleep(self.interval)


async def list_smtc_players() -> None:
    from winrt.windows.media.control import GlobalSystemMediaTransportControlsSessionManager as Manager

    manager = await Manager.request_async()
    sessions = list(manager.get_sessions())
    if not sessions:
        print("No media sessions. Start playback in a player that shows in the Windows volume flyout.")
    for sess in sessions:
        props = await sess.try_get_media_properties_async()
        status = {3: "stopped", 4: "playing", 5: "paused"}.get(int(sess.get_playback_info().playback_status), "other")
        who = f"{props.artist} - {props.title}" if props else "(no metadata)"
        print(f"{sess.source_app_user_model_id}\t{status}\t{who}")
    pos = aimp_position()
    print("AIMP Remote API: " + (f"reachable, position {pos:.1f}s" if pos is not None else "not reachable"))
    block = read_aimp_block()
    if block is None:
        print("AIMP track info: not available")
    else:
        info = parse_aimp_file_info(block)
        if info:
            print(f"AIMP track info: {info['artist']} - {info['title']}  [{info['filename']}]")
        else:
            print("AIMP track info: layout not recognised. Please send me this line:")
            print(block[:128].hex())

