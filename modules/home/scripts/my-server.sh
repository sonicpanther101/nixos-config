#!/usr/bin/env bash
# Prints a short tmux reminder, then logs in to the server.
#   my-server           resume the first tmux session no window is showing
#                       ("main", then "main-2", ...), or start a new one
#   my-server <name>    resume (or start) the session <name>
# Every terminal window gets its own screen; only windows given the same name
# show the same one. Running commands survive closing this
# terminal. Set MY_SERVER_HOST if the server isn't reachable as "server".
bold=$'\e[1m'; dim=$'\e[2m'; reset=$'\e[0m'

cat <<GUIDE
${bold}tmux on the server${reset} ${dim}(session "${1:-first free: main, main-2, ...}")${reset}

  ${bold}Ctrl-b d${reset}     detach and log out, commands keep running
  ${bold}Ctrl-b c${reset}     new window for a second task
  ${bold}Ctrl-b n / p${reset} next / previous window
  ${bold}Ctrl-b [${reset}     scroll back (q to leave), the mouse wheel works too
    ${bold}K / J${reset}      30 lines up / down      ${bold}Ctrl-u / Ctrl-d${reset}  half a page
    ${bold}g / G${reset}      top / bottom of history
    ${bold}5000k${reset}      5000 lines up (any number, then k or j)
  ${bold}Ctrl-b g${reset}     type a number, jump that many lines back from the bottom
  ${bold}Ctrl-b r${reset}     reload the tmux config

  ${bold}my-server${reset} in each terminal window gives every window its own session.
  ${bold}my-server <name>${reset} picks one (same name = same screen).
  The name is shown bottom left. List them with: tmux ls

  Closing this terminal is fine too, it counts as a detach.
  ${bold}Don't type exit${reset} in the last window: that ends the session and
  stops whatever is running in it.

GUIDE

host="${MY_SERVER_HOST:-100.73.104.32}"

if [[ -n $1 ]]; then
  exec ssh -t "$host" tmux new-session -A -s "$1"
fi

# Runs on the server: skip every session that a window is already showing
pick='s=main; i=1
while tmux ls -F "#{session_name} #{?session_attached,busy,free}" 2>/dev/null | grep -qx "$s busy"; do
  i=$((i+1)); s=main-$i
done
exec tmux new-session -A -s "$s"'
exec ssh -t "$host" "$pick"
