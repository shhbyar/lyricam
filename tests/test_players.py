import asyncio
import sys
import threading
import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from lyricam import players
from lyricam.lyrics import Track


class TL:
    def __init__(s, pos, upd, end):
        s.position, s.last_updated_time = timedelta(seconds=pos), upd
        s.start_time, s.end_time = timedelta(0), timedelta(seconds=end)


class Info:
    def __init__(s, status): s.playback_status, s.playback_rate = status, 1.0


class Props:
    def __init__(s, title, artist, album="", aa=""): s.title, s.artist, s.album_title, s.album_artist = title, artist, album, aa


class Session:
    def __init__(s, app, props, status, pos, end, upd=None):
        s.source_app_user_model_id, s._p, s._st, s._pos, s._end = app, props, status, pos, end
        s._upd = upd or datetime.now(timezone.utc)
    async def try_get_media_properties_async(s): return s._p
    def get_playback_info(s): return Info(s._st)
    def get_timeline_properties(s): return TL(s._pos, s._upd, s._end)


class Manager:
    sessions: list = []
    @classmethod
    async def request_async(cls): return cls()
    def get_sessions(self): return list(Manager.sessions)
    def get_current_session(self): return Manager.sessions[0] if Manager.sessions else None


@pytest.fixture
def fake_winrt(monkeypatch):
    mod = types.ModuleType("winrt.windows.media.control")
    mod.GlobalSystemMediaTransportControlsSessionManager = Manager
    for n in ("winrt", "winrt.windows", "winrt.windows.media"):
        monkeypatch.setitem(sys.modules, n, types.ModuleType(n))
    monkeypatch.setitem(sys.modules, "winrt.windows.media.control", mod)
    monkeypatch.setattr(players, "load_lyrics", lambda t: ([(0.0, "a"), (60.0, "b")], "fake", "x"))
    Manager.sessions = []
    return Manager


def run_poller(poller):
    threading.Thread(target=lambda: asyncio.run(poller.run()), daemon=True).start()


def test_smtc_position_extrapolation():
    now = datetime.now(timezone.utc)
    f = players.smtc_position
    assert f(10.0, now - timedelta(seconds=3), now, True, 1.0) == 13.0
    assert f(10.0, now - timedelta(seconds=3), now, False, 1.0) == 10.0
    assert f(10.0, datetime(1, 1, 1, tzinfo=timezone.utc), now, True, 1.0) == 10.0
    assert f(10.0, (now - timedelta(seconds=2)).replace(tzinfo=None), now, True, 2.0) == 14.0


def test_aimp_position_is_none_off_windows():
    assert players.aimp_position() is None


def test_aimp_position_message(monkeypatch):
    import ctypes
    sent = {}
    u = types.SimpleNamespace()

    class Fn:
        def __init__(s, f): s.f, s.argtypes, s.restype = f, None, None
        def __call__(s, *a): return s.f(*a)

    def send(hwnd, msg, w, l, flags, timeout, ptr):
        sent.update(hwnd=hwnd, msg=msg, w=w, flags=flags)
        ptr.contents.value = 83500
        return 1

    u.FindWindowW = Fn(lambda cls, title: 4242 if cls == "AIMP2_RemoteInfo" else 0)
    u.SendMessageTimeoutW = Fn(send)
    monkeypatch.setattr(players.sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "WinDLL", lambda name: u, raising=False)
    monkeypatch.setattr(players, "_user32", None)
    assert players.aimp_position() == 83.5
    assert sent["msg"] == 0x477 and sent["w"] == 0x20 and sent["flags"] == 2
    u.SendMessageTimeoutW = Fn(lambda *a: 0)
    monkeypatch.setattr(players, "_user32", u)
    assert players.aimp_position() is None


def test_smtc_poller_prefers_aimp_remote_position(fake_winrt, monkeypatch):
    fake_winrt.sessions = [Session("AIMP.exe", Props("Out Of Love", "Alessia Cara, X"), 4, 0.0, 227,
                                   upd=datetime(1, 1, 1, tzinfo=timezone.utc))]
    remote = {"v": 61.25}
    monkeypatch.setattr(players, "aimp_position", lambda: remote["v"])
    snaps = []
    run_poller(players.SmtcPoller(snaps.append))
    time.sleep(1.0)
    assert abs(snaps[-1].position - 61.25) < 1e-6 and snaps[-1].track.duration == 227
    remote["v"] = None
    time.sleep(0.6)
    assert snaps[-1].position == 0.0                      # falls back to the media session


def test_smtc_poller_picks_playing_and_survives_errors(fake_winrt):
    now = datetime.now(timezone.utc)
    fake_winrt.sessions = [Session("Chrome", Props("v", "c"), 5, 0, 100),
                           Session("Spotify.exe", Props("hate to be lame", "Lizzy McAlpine, FINNEAS"), 4, 30.0, 156,
                                   upd=now - timedelta(seconds=2))]
    snaps = []
    run_poller(players.SmtcPoller(snaps.append))
    time.sleep(1.2)
    s = snaps[-1]
    assert s.track.title == "hate to be lame" and s.playing and 31.5 < s.position < 34

    class Bad(Session):
        def get_playback_info(s): raise OSError("boom")

    fake_winrt.sessions = [Bad("X", Props("t", "a"), 4, 0, 1)]
    time.sleep(0.7)
    fake_winrt.sessions = [Session("Y", Props("back", "b"), 4, 1, 50)]
    time.sleep(0.8)
    assert snaps[-1].track and snaps[-1].track.title == "back"
    fake_winrt.sessions = []
    time.sleep(0.7)
    assert snaps[-1].track is None


# ---- AIMP track info (shared memory block) ---------------------------------------------------
import struct

from lyricam import lyrics


def make_aimp_block(artist="Alessia Cara", title="Out Of Love", album="In The Meantime",
                    filename=r"D:\Music\Alessia Cara - Out Of Love.mp3", layout="packed",
                    trailing=0, tail=b"", duration=227000):
    strings = ["%s" % album, artist, "2021", filename, "Pop", title]
    lens = [len(x) for x in strings]
    if layout == "packed":
        head = struct.pack("<IIIII", 0, 1, 320000, 2, duration) + struct.pack("<q", 5_000_000) \
            + struct.pack("<III", 0, 44100, 3) + struct.pack("<6I", *lens)
    else:  # 8-byte aligned: 4 bytes of padding before the int64, header padded to a multiple of 8
        head = struct.pack("<IIIII", 0, 1, 320000, 2, duration) + b"\0" * 4 + struct.pack("<q", 5_000_000) \
            + struct.pack("<III", 0, 44100, 3) + struct.pack("<6I", *lens)
        head += b"\0" * (-len(head) % 8)
    head += b"\0" * trailing
    head = struct.pack("<I", len(head)) + head[4:]
    body = "".join(strings).encode("utf-16-le")
    return (head + body + tail).ljust(2048, b"\0")


@pytest.mark.parametrize("layout,trailing", [("packed", 0), ("packed", 24), ("aligned", 0), ("aligned", 24)])
def test_parse_aimp_block_layouts(layout, trailing):
    info = players.parse_aimp_file_info(make_aimp_block(layout=layout, trailing=trailing))
    assert info and (info["artist"], info["title"], info["album"]) == ("Alessia Cara", "Out Of Love", "In The Meantime")
    assert info["filename"] == r"D:\Music\Alessia Cara - Out Of Love.mp3" and info["genre"] == "Pop"


def test_parse_aimp_block_persian_and_stale_bytes():
    block = make_aimp_block(artist="\u0647\u0627\u06cc\u062f\u0647", title="\u0645\u0647\u0645\u0627\u0646",
                            tail=b"\xde\xad\xbe\xef" * 20)       # leftovers from a longer previous track
    info = players.parse_aimp_file_info(block)
    assert info["title"] == "\u0645\u0647\u0645\u0627\u0646" and info["artist"] == "\u0647\u0627\u06cc\u062f\u0647"


def test_parse_aimp_block_rejects_garbage():
    assert players.parse_aimp_file_info(b"\0" * 2048) is None
    assert players.parse_aimp_file_info(b"\xff" * 2048) is None
    assert players.parse_aimp_file_info(b"short") is None


def test_track_from_aimp(monkeypatch):
    info = players.parse_aimp_file_info(make_aimp_block())
    monkeypatch.setattr(players.os.path, "isfile", lambda p: True)
    t = players.track_from_aimp(info)
    assert t.artists == ("Alessia Cara",) and t.duration == 227 and t.url == "file:///D:/Music/Alessia%20Cara%20-%20Out%20Of%20Love.mp3"
    # on Windows the url turns back into a normal path (drive letters, spaces)
    import nturl2path
    monkeypatch.setattr(lyrics, "url2pathname", nturl2path.url2pathname)
    assert str(t.local_path).replace("/", "\\") == r"D:\Music\Alessia Cara - Out Of Love.mp3"
    monkeypatch.setattr(players.os.path, "isfile", lambda p: False)
    assert players.track_from_aimp(info).url == ""                       # streams / cue entries: no file
    seconds = players.track_from_aimp({**info, "duration": 227})          # an AIMP that reports seconds
    assert seconds.duration == 227


def test_unc_paths(monkeypatch):
    import nturl2path
    monkeypatch.setattr(lyrics, "url2pathname", nturl2path.url2pathname)
    t = Track(("a",), "t", "", 0, "file://server/share/My%20Music/a.mp3")
    assert str(t.local_path).replace("/", "\\") == r"\\server\share\My Music\a.mp3"


def test_poller_follows_aimp_when_windows_has_no_sessions(fake_winrt, monkeypatch):
    fake_winrt.sessions = []                                     # exactly what --list-players showed
    info = players.parse_aimp_file_info(make_aimp_block())
    remote = {"pos": 12.5, "info": info}
    monkeypatch.setattr(players, "read_aimp_block", lambda: make_aimp_block() if remote["info"] else None)
    monkeypatch.setattr(players, "aimp_position", lambda: remote["pos"])
    monkeypatch.setattr(players.os.path, "isfile", lambda p: True)
    snaps = []
    run_poller(players.SmtcPoller(snaps.append))
    time.sleep(1.0)
    s = snaps[-1]
    assert s.track and s.track.title == "Out Of Love" and abs(s.position - 12.5) < 1e-6
    assert s.track.url.startswith("file:///D:/Music/")
    remote["pos"] = 40.0
    time.sleep(0.6)
    assert abs(snaps[-1].position - 40.0) < 1e-6
    remote["info"] = None                                        # AIMP closed
    time.sleep(0.7)
    assert snaps[-1].track is None
