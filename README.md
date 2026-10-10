# lyricam

Transparent, always-on-top, click-through synced lyrics for whatever you're playing (well, almost).
Now-playing info comes from MPRIS (Linux) or the Windows media session (AIMP's Remote API);
lyrics come from a `.lrc` next to the file, tags, a local cache, or LRCLIB.

## Run from source

Linux (bash):
``` bash
    python -m venv .venv; source .venv/bin/activate
    pip install -e .
    lyricam --debug
```

Windows (PowerShell):
```
    py -m venv .venv; .venv\Scripts\Activate.ps1
    pip install -e .
    lyricam --list-players
    lyricam --debug
```

## Configuration

`~/.config/lyricam/config.json` on Linux, 
`%APPDATA%\lyricam\config.json` on Windows. 
It is created with every default on first run. Command-line flags override it (`lyricam --help` lists them, every
setting is also a flag; `lyricam --print-config` shows the effective values). Tray menu: lock/unlock,
open config, open fonts folder. After dragging the overlay, lock it again and the position is saved.

## AIMP on Windows

AIMP often doesn't show up in Windows' media sessions (`lyricam --list-players` prints none). lyricam then
reads the track, its file path and the position straight from AIMP's Remote API, so `.lrc` files next to
the tracks, embedded tags and `embed` all work. `--list-players` ends with what AIMP reports; if it says
the layout isn't recognised, send the printed hex line.

## Fonts

Persian/Arabic-script text and Latin text use different fonts (`font_farsi`, `font_latin`).
Bundled: Sahel and Tinos (a Times New Roman look-alike); Times New Roman itself can't be redistributed,
so it's used when installed (Windows) and Tinos otherwise. Drop any `.ttf`/`.otf` into the fonts folder
(`<config dir>/fonts`) and use its family name in the config.

## Tests

    pip install -e ".[test]"; pytest


by @shhbyar and claude.ai
