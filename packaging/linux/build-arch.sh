#!/usr/bin/env bash
# Builds dist/lyricam-<version>-1-any.pkg.tar.zst for Arch / Manjaro. Run as your normal user (not root).
set -euo pipefail
cd "$(dirname "$0")/../.."

ver=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' src/lyricam/__init__.py)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/lyricam-$ver"
tar --exclude=.git --exclude=build --exclude=dist --exclude=.venv --exclude=__pycache__ \
    --exclude='*.egg-info' --exclude=.pytest_cache -cf - . | tar -xf - -C "$work/lyricam-$ver"
tar -C "$work" -czf "$work/lyricam-$ver.tar.gz" "lyricam-$ver"

cp packaging/linux/PKGBUILD "$work/PKGBUILD"
sed -i "s/^pkgver=.*/pkgver=$ver/" "$work/PKGBUILD"
(cd "$work" && makepkg -sf --noconfirm)   # -s: install missing build dependencies with pacman

mkdir -p dist
cp "$work"/*.pkg.tar.zst dist/
echo
echo "Built: $(ls dist/lyricam-$ver-*.pkg.tar.zst)"
echo "Install with: sudo pacman -U dist/lyricam-$ver-1-any.pkg.tar.zst"
