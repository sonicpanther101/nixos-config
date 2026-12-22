#!/usr/bin/env bash
# Prints a short tmux reminder, then logs in to the server.
# The server drops every SSH login into the tmux session "main", so running
# commands survive closing this terminal. Set MY_SERVER_HOST if the server
# isn't reachable as "server".
bold=$'\e[1m'; dim=$'\e[2m'; reset=$'\e[0m'

cat <<GUIDE
${bold}tmux on the server${reset} ${dim}(you land in session "main" automatically)${reset}

  ${bold}Ctrl-b d${reset}     detach and log out, commands keep running
  ${bold}Ctrl-b c${reset}     new window for a second task
  ${bold}Ctrl-b n / p${reset} next / previous window
  ${bold}Ctrl-b [${reset}     scroll back (q to leave), the mouse wheel works too
    ${bold}K / J${reset}      30 lines up / down      ${bold}Ctrl-u / Ctrl-d${reset}  half a page
    ${bold}g / G${reset}      top / bottom of history
    ${bold}5000k${reset}      5000 lines up (any number, then k or j)
  ${bold}Ctrl-b g${reset}     type a number, jump that many lines back from the bottom

  Closing this terminal is fine too, it counts as a detach.
  ${bold}Don't type exit${reset} in the last window: that ends the session and
  stops whatever is running in it.

GUIDE

exec ssh adam@100.73.104.32
