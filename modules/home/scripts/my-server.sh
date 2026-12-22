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
  ${bold}Ctrl-b [${reset}     scroll back (q to leave), mouse wheel works too

  Closing this terminal is fine too, it counts as a detach.
  ${bold}Don't type exit${reset} in the last window: that ends the session and
  stops whatever is running in it.

GUIDE

exec ssh adam@100.73.104.32
