# lyricam

Transparent, always-on-top, click-through synced lyrics for whatever you're playing.
Now-playing info comes from MPRIS (Linux) or the Windows media session (+ AIMP's Remote API for
the position); lyrics come from a `.lrc` next to the file, tags, a local cache, or LRCLIB.

## Run from source

Linux (fish):

    python -m venv .venv; source .venv/bin/activate.fish
    pip install -e .
    lyricam --debug

Windows (PowerShell):

    py -m venv .venv; .venv\Scripts\Activate.ps1
    pip install -e .
    lyricam --list-players
    lyricam --debug

## Configuration

`~/.config/lyricam/config.json` on Linux, `%APPDATA%\lyricam\config.json` on Windows. It is created
with every default on first run. Command-line flags override it (`lyricam --help` lists them, every
setting is also a flag; `lyricam --print-config` shows the effective values). Tray menu: lock/unlock,
open config, open fonts folder. After dragging the overlay, lock it again and the position is saved.

## Proxy (SOCKS5 / HTTP)

Only the LRCLIB requests use it. Set `"proxy"` in the config, or pass `--proxy`:

    socks5h://127.0.0.1:1080            SOCKS5, the proxy resolves host names (best when DNS is filtered)
    socks5://user:pass@127.0.0.1:1080   SOCKS5 with a login; the host name is resolved on this machine
    http://127.0.0.1:8080               HTTP(S) proxy
    127.0.0.1:1080                      shorthand for socks5h://
    none                                connect directly, ignoring any system / ALL_PROXY setting

Without a `proxy` setting, lyricam follows `ALL_PROXY` / `HTTPS_PROXY` (SOCKS URLs included) and the
Windows system proxy. A local mirror (`lrclib_url` on 127.0.0.1) is never proxied. Test it with
`lyricam --check-network`; if the proxy is down you get an error, not a silent direct connection.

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

## Arch / Manjaro package

    packaging/linux/build-arch.sh
    sudo pacman -U dist/lyricam-*-any.pkg.tar.zst

Uses the distro's `pyside6`, `python-mutagen`, `python-pysocks` and `python-dbus-fast`, so the package is
small (no bundled Qt). It installs the `lyricam` command, a menu entry and the font licences. To start it
at login: `cp /usr/share/applications/lyricam.desktop ~/.config/autostart/`.

## Windows installer

    packaging\windows\build.ps1            # add  -AcceptEula wix7  if WiX 7 asks for it

Produces `dist\lyricam-<version>-x64.msi` (WiX, per-user, Start-menu shortcut) and a portable zip.

## Tests

    pip install -e ".[test]"; pytest
