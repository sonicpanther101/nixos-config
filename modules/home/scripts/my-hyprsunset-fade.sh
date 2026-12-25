#!/usr/bin/env bash
# Fades hyprsunset between day and night, one step per second.
# Usage: my-hyprsunset-fade.sh DAY_HHMM NIGHT_HHMM FADE_SECONDS NIGHT_KELVIN NIGHT_GAMMA_PERCENT

day_start=$1
night_start=$2
steps=$3
night_temp=$4
night_gamma=$5
day_temp=6600 # hyprsunset's colour matrix is practically neutral here

apply() {
  if (( $1 == 0 )); then
    hyprctl hyprsunset identity && hyprctl hyprsunset gamma 100
  else
    hyprctl hyprsunset temperature $(( day_temp - (day_temp - night_temp) * $1 / steps )) &&
      hyprctl hyprsunset gamma $(( 100 - (100 - night_gamma) * $1 / steps ))
  fi >/dev/null
}

# 0 is full day, $steps is full night, -1 means nothing has been applied yet
level=-1

while true; do
  printf -v now '%(%H%M)T' -1
  if (( 10#$now >= 10#$night_start || 10#$now < 10#$day_start )); then
    target=$steps
  else
    target=0
  fi

  # Jump straight to the target on startup, otherwise move one step towards it
  if (( level < 0 )); then
    next=$target
  else
    next=$(( level + (target > level) - (target < level) ))
  fi

  # A failed apply (hyprsunset not ready yet) is retried on the next pass
  if (( next != level )) && apply "$next"; then
    level=$next
  fi

  sleep 1
done
