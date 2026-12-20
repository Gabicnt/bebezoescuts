#!/bin/sh
# Bebezão Cuts (fork Açoguibo) — Linux/macOS. Precisa python3 + ffmpeg no PATH.
set -e
cd "$(dirname "$0")"
exec python3 scripts/server.py "$@"
