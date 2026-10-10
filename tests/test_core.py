import json
import os
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

from lyricam import lyrics
from lyricam.config import SCHEMA, Config
from lyricam.fonts import font_chains, script_runs
from lyricam.lrc import parse_lrc
from lyricam.lyrics import Track, artist_candidates, fetch_lrclib, title_variants


# ---- LRC --------------------------------------------------------------------------
def test_parse_lrc():
    txt = "[ar:X]\n[offset:+500]\n[00:01.00][00:05.5] hello\n[00:03.20]<00:03.20>wor<00:03.50>ld\n[01:02:50]\n[bad"
    assert parse_lrc(txt) == [(0.5, "hello"), (2.7, "world"), (5.0, "hello"), (62.0, "")]


# ---- tracks and LRCLIB -----------------------------------------------------------------
LONG = "Alessia Cara, Rick Nowels, Dean Reid, Brian Griffin"


def test_artist_candidates_and_titles():
    t = Track((LONG,), "Out Of Love", "Alb", 227, "")
    assert artist_candidates(t)[:2] == [LONG, "Alessia Cara"]
    assert title_variants("Song (feat. X) - Remastered 2011")[1] == "Song"


def test_duration_is_not_identity():
    a, b = Track(("A",), "T", "", 0, ""), Track(("A",), "T", "", 200, "")
    assert a == b and hash(a) == hash(b)


def test_fetch_falls_back_to_search(monkeypatch):
    t = Track((LONG,), "Out Of Love", "Alb", 227, "")
    hit = {"trackName": "Out of Love", "artistName": "Alessia Cara", "duration": 228, "syncedLyrics": "[00:01.00] hi"}

    def fake(path, params, **kw):
        return None if path == "/api/get" else [hit, {**hit, "artistName": "Other", "duration": 300, "syncedLyrics": "x"}]

    monkeypatch.setattr(lyrics, "_http_json", fake)
    assert fetch_lrclib(t) == "[00:01.00] hi"
    monkeypatch.setattr(lyrics, "_http_json",
                        lambda p, q, **k: None if p == "/api/get" else [{**hit, "duration": 260}])
    assert fetch_lrclib(t) is None  # wrong length


def test_exact_lookup_tries_each_artist(monkeypatch):
    t = Track((LONG,), "Out Of Love", "", 227, "")
    seen = []

    def fake(path, params, **kw):
        seen.append(params["artist_name"])
        return {"syncedLyrics": "ok"} if params["artist_name"] == "Alessia Cara" else None

    monkeypatch.setattr(lyrics, "_http_json", fake)
    assert fetch_lrclib(t) == "ok" and seen == [LONG, "Alessia Cara"]


def test_http_retries_503_but_not_404(monkeypatch):
    import io
    calls = {"n": 0}

    class Resp(io.BytesIO):
        def __enter__(self): return self
        def __exit__(self, *a): pass

    def flaky(req, timeout=0):
        calls["n"] += 1
        if calls["n"] < 3:
            raise urllib.error.HTTPError("u", 503, "x", {}, None)
        return Resp(b'{"ok": 1}')

    monkeypatch.setattr(lyrics.urllib.request, "urlopen", flaky)
    monkeypatch.setattr(lyrics.time, "sleep", lambda s: None)
    assert lyrics._http_json("/api/get", {}) == {"ok": 1} and calls["n"] == 3

    def gone(req, timeout=0):
        raise urllib.error.HTTPError("u", 404, "x", {}, None)

    monkeypatch.setattr(lyrics.urllib.request, "urlopen", gone)
    assert lyrics._http_json("/api/get", {}) is None


# ---- embedding ------------------------------------------------------------------------
@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg to make test audio")
@pytest.mark.parametrize("ext,codec", [("mp3", "libmp3lame"), ("flac", "flac"), ("ogg", "libvorbis"),
                                       ("opus", "libopus"), ("m4a", "aac")])
def test_embed_roundtrip_and_safety(tmp_path, ext, codec):
    path = tmp_path / f"a.{ext}"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "sine=duration=1",
                    "-c:a", codec, str(path)], check=True)
    lrc = "[00:01.00]Hello\n[00:02.00]\u0633\u0644\u0627\u0645\n"
    assert lyrics.embed_lyrics(path, lrc) is True
    assert lyrics.embed_lyrics(path, lrc) is False                      # idempotent
    assert lyrics.read_embedded_lrc(path).strip() == lrc.strip()
    assert lyrics.embed_lyrics(path, "[00:09.00]other\n") is False       # won't clobber synced lyrics
    assert lyrics.embed_lyrics(path, "[00:09.00]other\n", overwrite=True) is True
    assert not list(tmp_path.glob(".*lyricam*"))                         # no temp files left


# ---- config -----------------------------------------------------------------------------
def test_config_first_run_writes_defaults(tmp_path):
    cfg = Config.load(tmp_path / "c.json")
    data = json.loads((tmp_path / "c.json").read_text())
    assert all(k in data for k in SCHEMA) and cfg.font_farsi == "Sahel" and cfg.font_latin == "Times New Roman"


def test_config_layers_and_validation(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"_note": "hi", "offset": 0.5, "width": "wide", "bogus": 1, "context": False, "x": 10}))
    cfg = Config.load(path)
    assert cfg.offset == 0.5 and cfg.context is False and cfg.x == 10
    assert cfg.width == 1100                       # wrong type -> default
    assert any("width" in p for p in cfg.problems) and any("bogus" in p for p in cfg.problems)
    cfg.apply_overrides({"offset": -1.0, "context": None, "font_size": 50})
    assert cfg.offset == -1.0 and cfg.context is False and cfg.font_size == 50   # None doesn't override


def test_config_save_keys_keeps_the_rest(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"_note": "mine", "unknown_but_mine": [1, 2], "offset": 1}))
    cfg = Config.load(path)
    cfg.save_keys(x=5, y=6)
    data = json.loads(path.read_text())
    assert data == {"_note": "mine", "unknown_but_mine": [1, 2], "offset": 1, "x": 5, "y": 6}


def test_config_bad_file_falls_back(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{ not json")
    cfg = Config.load(path)
    assert cfg.width == 1100 and cfg.problems


def test_bool_is_not_a_number(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"width": True}))
    assert Config.load(path).width == 1100


# ---- fonts ---------------------------------------------------------------------------------
def test_script_runs():
    assert script_runs("hello") == [(0, 5, "latin")]
    assert script_runs("\u0633\u0644\u0627\u0645 \u062f\u0646\u06cc\u0627") == [(0, 9, "fa")]
    runs = script_runs("I love \u062a\u0648, baby!")
    assert [r[2] for r in runs] == ["latin", "fa", "latin"]
    assert runs[0] == (0, 7, "latin")             # trailing space stays with the English before it
    assert script_runs(" \u0633")[0][2] == "fa"   # leading neutral takes the next letter's script
    assert script_runs("") == []


def test_font_chains_only_installed():
    chains = font_chains("Times New Roman", "Sahel", {"sahel", "tinos"})
    assert chains["fa"][0] == "Sahel" and chains["latin"][0] == "Tinos"
    chains = font_chains("Times New Roman", "Sahel", {"times new roman", "sahel", "tinos"})
    assert chains["latin"][0] == "Times New Roman" and chains["fa"][0] == "Sahel"


def test_overlay_uses_each_font_for_its_script(qapp, tmp_path):
    from lyricam.overlay import Overlay
    ov = Overlay(Config(tmp_path / "c.json"))
    layout, _ = ov.make_layout("Hello \u0633\u0644\u0627\u0645 world", 40, True)
    fam = {}
    for run in layout.glyphRuns():
        raw = run.rawFont()
        fam.setdefault(raw.familyName(), 0)
        fam[raw.familyName()] += len(run.glyphIndexes())
    assert "Sahel" in fam and "Tinos" in fam, fam


def test_overlay_render_and_position_saving(qapp, tmp_path):
    from lyricam.overlay import Overlay
    from lyricam.players import Snapshot
    cfg = Config(tmp_path / "c.json")
    ov = Overlay(cfg)
    t = Track(("A",), "T", "", 10, "")
    ov.on_snapshot(Snapshot(t, [(0, "one"), (5, "\u0633\u0644\u0627\u0645 \u062f\u0646\u06cc\u0627 two"), (9, "three")], 6.0, True, ""))
    assert ov.rows[:3] == ("one", "\u0633\u0644\u0627\u0645 \u062f\u0646\u06cc\u0627 two", "three")
    assert not ov.grab().isNull()
    ov.set_locked(False)
    ov.move(123, 77)
    ov.set_locked(True)
    saved = json.loads((tmp_path / "c.json").read_text())
    assert (saved["x"], saved["y"]) == (123, 77)


# ---- logging -----------------------------------------------------------------------------
def test_crash_logging_writes_to_file_even_without_debug(monkeypatch):
    import sys
    import threading
    from lyricam import util

    monkeypatch.setattr(util, "DEBUG", False)
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)
    monkeypatch.setattr(threading, "excepthook", threading.excepthook)
    monkeypatch.setattr(sys, "stderr", None)           # like a windowed Windows build
    util.install_crash_logging()

    def boom():
        raise RuntimeError("poller exploded")

    t = threading.Thread(target=boom)
    t.start()
    t.join()
    text = util.log_file().read_text(encoding="utf-8")
    assert "CRASH" in text and "poller exploded" in text


def test_debug_log_goes_to_file_without_a_console(monkeypatch):
    import sys
    from lyricam import util

    monkeypatch.setattr(sys, "stderr", None)
    util.set_debug(True)
    try:
        util.log("hello from a windowed build")
    finally:
        util.set_debug(False)
    assert "hello from a windowed build" in util.log_file().read_text(encoding="utf-8")
