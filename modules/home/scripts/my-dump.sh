#!/usr/bin/env bash
# Usage:
#   my-dump                          → dump all files from ~/nixos-config
#   my-dump ~/other                  → dump all files from ~/other
#   my-dump nvidia intel             → AND match (default)
#   my-dump ~/other nvidia intel     → AND match in ~/other
#   my-dump -o nvidia intel          → OR match
#   my-dump -a nvidia intel          → AND match explicitly
#   my-dump -d ~/other nvidia        → explicit folder
#   my-dump -z ~/other               → zip the folder
#   my-dump -t nvidia                → copy the dump's text instead of the file
#   my-dump -h                       → help
#
# The finished .txt (or the .zip with -z) is copied to the clipboard as a FILE, so it
# can be pasted into a browser upload box or a file manager. -t copies the text itself.

mode="and"
target=""
do_zip=false
copy_text=false

show_help() {
  cat <<EOF
Usage: my-nixdump [options] [folder] [keywords...]

Options:
  -a        Match ALL keywords (AND) [default]
  -o        Match ANY keyword (OR)
  -d DIR    Target directory (default: ~/nixos-config)
  -z        Zip the target directory (ignores keywords)
  -t        Clipboard gets the dump's text instead of the file (not with -z)
  -h        Show this help

If the first positional argument is an existing directory, it is used as the target.

Examples:
  my-dump
  my-dump ~/my-project
  my-dump nvidia intel
  my-dump ~/my-project -o audio pipewire
  my-dump -d ~/my-project -a nvidia intel
  my-dump -z ~/my-project
EOF
}

# Parse flags
while getopts ":hoaztd:" opt; do
  case "$opt" in
    h) show_help; exit 0 ;;
    o) mode="or" ;;
    a) mode="and" ;;
    z) do_zip=true ;;
    t) copy_text=true ;;
    d) target="$OPTARG" ;;
    \?) echo "Unknown option: -$OPTARG" >&2; show_help; exit 1 ;;
    :)  echo "Missing argument for -$OPTARG" >&2; exit 1 ;;
  esac
done

shift $((OPTIND - 1))

# If no explicit -d target and the first positional is a directory, use it
if [[ -z "$target" ]] && [[ $# -gt 0 ]] && [[ -d "$1" ]]; then
  target="$1"
  shift
fi

keywords=("$@")

# Default target
[[ -z "$target" ]] && target="$HOME/nixos-config"

if [[ ! -d "$target" ]]; then
  echo "Error: '$target' is not a directory" >&2
  exit 1
fi

# Normalize to absolute path, then cd
target="$(cd "$target" && pwd)"
cd "$target" || exit 1

folder_name=$(basename "$target")

# Put a file on the Wayland clipboard as a file (text/uri-list), the way a file manager's
# "copy" does, so Ctrl+V in a browser upload box or file manager pastes the file itself.
copy_file_to_clipboard() {
  local file="$1" uri
  if ! command -v wl-copy >/dev/null 2>&1; then
    echo "wl-copy not found, skipping clipboard" >&2
    return 1
  fi
  uri="file://$(printf '%s' "$file" | sed -e 's/%/%25/g' -e 's/ /%20/g' -e 's/#/%23/g' -e 's/?/%3F/g')"
  printf '%s\r\n' "$uri" | wl-copy --type text/uri-list && echo "File copied to clipboard"
}

if [[ "$do_zip" == true ]]; then
  zip_path="$HOME/${folder_name}.zip"
  rm -f "$zip_path"
  7z a "$zip_path" "$target"
  echo "Zipped to $zip_path"
  copy_file_to_clipboard "$zip_path"
  exit 0
fi

output=$(mktemp "/tmp/${folder_name}-XXXX.txt")

matches_file() {
  local file="$1"

  [[ ${#keywords[@]} -eq 0 ]] && return 0

  if [[ "$mode" == "and" ]]; then
    for kw in "${keywords[@]}"; do
      grep -qi "$kw" "$file" || return 1
    done
    return 0
  else
    for kw in "${keywords[@]}"; do
      grep -qi "$kw" "$file" && return 0
    done
    return 1
  fi
}

find . \
  \( -name "*.nix" -o -name "*.sh" -o -name "*.yaml" -o -name "*.md" \) \
  -not -path "*/.git/*" \
  | sort \
  | while read -r f; do
      if matches_file "$f"; then
        echo "========================================="
        echo "FILE: $f"
        echo "========================================="
        cat "$f"
        echo
      fi
    done > "$output"

echo "Written to $output"
wc -l "$output"
cp "$output" "$HOME/${folder_name}-dump.txt"

# Clipboard: the saved dump as a file (or, with -t, its text)
if [[ ! -s "$output" ]]; then
  echo "No files matched, clipboard left alone"
elif [[ "$copy_text" == true ]]; then
  if command -v wl-copy >/dev/null 2>&1; then
    wl-copy --type text/plain < "$output" && echo "Text copied to clipboard"
  else
    echo "wl-copy not found, skipping clipboard" >&2
  fi
else
  copy_file_to_clipboard "$HOME/${folder_name}-dump.txt"
fi
