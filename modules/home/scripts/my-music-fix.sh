#!/usr/bin/env bash
# Opens the music-fix menu (the things the Lidarr hook couldn't finish by itself).
# On the server it runs directly; from any other machine it logs in to the server first.
# Set MUSIC_FIX_HOST if the server isn't reachable as "server".
if command -v music-fix >/dev/null 2>&1; then
    exec music-fix "$@"
fi
# TERM is forced because the server may not know your terminal's own terminfo entry
exec ssh -t "${MUSIC_FIX_HOST:-server}" env TERM=xterm-256color music-fix "$@"
