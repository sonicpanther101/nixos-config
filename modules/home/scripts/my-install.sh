#!/usr/bin/env zsh

Help()
{
    echo
    echo "Syntax: scriptTemplate -[n|a|c|s|S|m|g|t|u|p|l|b|r|U|i|h]"
    echo "options:"
    echo "n     Don't check for changes"
    echo "a     Restart ags"
    echo "c     Fix corrupted db"
    echo "s     Skip install, just commit and push"
    echo "S     Server rebuild: commit and push ~/nixos-server, update server-config, rebuild"
    echo "      (-S -g builds ~/nixos-server as it is, -S -s only commits and pushes it)"
    echo "m     Git Commit Message"
    echo "g     Don't git commit"
    echo "t     Show error trace"
    echo "u     Git pull to update"
    echo "p     Launch shtris during the build"
    echo "l     Limit CPU/memory used for the rebuild (always on for the server)"
    echo "b     Use 'nh os boot' instead of 'switch' (stage for next reboot, don't activate now)"
    echo "r     Build on a remote build host (nh --build-host <user>@<ip>), e.g. build laptop kernels on the PC"
    echo "U     Build host user (implies -r). Prompted for if not given and no default for this host"
    echo "i     Build host IP/hostname (implies -r). Prompted for if not given and no default for this host"
    echo "h     Print this Help"
}

no_check=false
ags=false
message=""
corrupted_db=false
skip_install=false
skip_git=false
host=$(hostname)
show_trace=false
no_game=true
limit_resources=false
boot_mode=false
remote_build=false
build_user=""
build_ip=""
server_mode=false
server_dir="$HOME/nixos-server"
server_mirror="https://github.com/sonicpanther101/nixos-server"
override_args=()
pulled_from=""   # commit we were on before an automatic pull

# Default build host (the PC) for each laptop. The local IP is stable on the
# home network and isn't private. Hosts not listed here get prompted instead.
default_build_user=""
default_build_ip=""
case ${host} in
    laptop-1)
        default_build_user="adam"
        default_build_ip=""
        ;;
    laptop-2)
        default_build_user="adam"
        default_build_ip=""
        ;;
    server)
        # The server runs other services, so always leave CPU/memory free
        # for them (same as passing -l).
        limit_resources=true
        ;;
esac

while getopts "anhtcsSgpulbrU:i:m:" option; do
    case $option in
        h)
            Help
            exit;;
        n)
            no_check=true;;
        a)
            ags=true;;
        c)
            corrupted_db=true;;
        s)
            skip_install=true;;
        S)
            server_mode=true;;
        g)
            skip_git=true;;
        t)
            show_trace=true;;
        u)
            cd ~/nixos-config && git pull;;
        p)
            no_game=false;;
        l)
            limit_resources=true;;
        b)
            boot_mode=true;;
        r)
            remote_build=true;;
        U)
            build_user="$OPTARG"
            remote_build=true;;
        i)
            build_ip="$OPTARG"
            remote_build=true;;
        m)
            message="$OPTARG";;
        \?)
            echo "Error: Invalid option"
            exit;;
    esac
done

set -e

# Vars
username=$(whoami)

# Colors
NORMAL=$(tput sgr0)
RED=$(tput setaf 1)
GREEN=$(tput setaf 2)
BLUE=$(tput setaf 4)

print_hm_logs() {
    echo -e "\n${RED}Home Manager failed — showing last 20 log lines${NORMAL}\n"
    sudo journalctl -u home-manager-${username}.service -n 20 --no-pager || true
}

# --- shtris split helpers -------------------------------------------------
shtris_win_id=""
shtris_prev_layout=""

start_shtris() {
    [[ $no_game == true ]] && return
    [[ -z "$KITTY_WINDOW_ID" ]] && return          # not inside kitty
    command -v shtris &> /dev/null || return       # shtris not installed
    command -v kitty &> /dev/null || return

    # --location=vsplit only produces a real left/right split when the
    # active layout is "splits" — remember the current layout so we can
    # switch to splits, then put it back when we're done.
    shtris_prev_layout=$(kitty @ ls 2> /dev/null \
        | grep -o '"layout_name": *"[^"]*"' | head -1 \
        | sed -E 's/.*"([^"]+)"$/\1/')

    kitty @ goto-layout splits &> /dev/null || true

    shtris_win_id=$(kitty @ launch \
        --type=window \
        --location=vsplit \
        --title="shtris" \
        shtris 2> /dev/null) || shtris_win_id=""

    if [[ -z "$shtris_win_id" ]]; then
        echo "(shtris: couldn't open split — is 'allow_remote_control yes' set in kitty.conf?)"
    fi
}

stop_shtris() {
    if [[ -n "$shtris_win_id" ]]; then
        kitty @ close-window --match id:$shtris_win_id &> /dev/null || true
        shtris_win_id=""
    fi
    if [[ -n "$shtris_prev_layout" ]]; then
        kitty @ goto-layout "$shtris_prev_layout" &> /dev/null || true
        shtris_prev_layout=""
    fi
}

# --- sudo keepalive ---------------------------------------------------------
# shtris takes keyboard focus once it opens, so if the build prompts for a
# sudo password AFTER that point there's no way to type it in without
# killing shtris first. Fix: authenticate sudo up front (while the main
# terminal still has focus) and keep the credential cache refreshed in the
# background so nothing inside the build ever has to prompt again.
sudo_refresh_pid=""

start_sudo_keepalive() {
    sudo -v || return 1
    ( while true; do sudo -n true; sleep 60; done ) 2> /dev/null &
    sudo_refresh_pid=$!
}

stop_sudo_keepalive() {
    if [[ -n "$sudo_refresh_pid" ]]; then
        kill "$sudo_refresh_pid" &> /dev/null || true
        wait "$sudo_refresh_pid" 2> /dev/null || true
        sudo_refresh_pid=""
    fi
}
# ---------------------------------------------------------------------------

# Safety net: no matter how/where the script exits (normal completion,
# `exit 0` early-outs, Ctrl-C, kill), make sure the shtris split and the
# sudo keepalive loop both get cleaned up. Both are no-ops if never started.
trap 'stop_shtris; stop_sudo_keepalive' EXIT
trap 'stop_shtris; stop_sudo_keepalive; exit 130' INT TERM
# ---------------------------------------------------------------------------

# --- remote build host --------------------------------------------------
# Order of precedence: -U / -i flags, then this host's defaults, then prompt.
resolve_build_host() {
    [[ $remote_build == true ]] || return 0

    [[ -z "$build_user" ]] && build_user="$default_build_user"
    [[ -z "$build_ip" ]] && build_ip="$default_build_ip"

    if [[ -z "$build_user" ]]; then
        echo "Build host user:"
        vared -p "" build_user
    fi
    if [[ -z "$build_ip" ]]; then
        echo "Build host IP or hostname:"
        vared -p "" build_ip
    fi

    if [[ -z "$build_user" ]] || [[ -z "$build_ip" ]]; then
        echo "${RED}Build host user and IP are both required, exiting.${NORMAL}"
        popd > /dev/null
        exit 1
    fi

    # The values end up in an eval'd command, so keep them to safe characters.
    if [[ ! "$build_user" =~ '^[A-Za-z_][A-Za-z0-9_-]*$' ]] || [[ ! "$build_ip" =~ '^[A-Za-z0-9.:-]+$' ]]; then
        echo "${RED}Invalid build host '${build_user}@${build_ip}', exiting.${NORMAL}"
        popd > /dev/null
        exit 1
    fi

    echo "Building remotely on ${BLUE}${build_user}@${build_ip}${NORMAL}"
}

install() {
    echo -e "\n${RED}START INSTALL PHASE${NORMAL}\n"

    local nh_action="switch"
    [[ $boot_mode == true ]] && nh_action="boot"

    local nh_cmd="nh os ${nh_action} -H ${host} ./"
    local extra_args=("${override_args[@]}")
    local cpu_weight=""
    local mem_max=""

    [[ $show_trace == true ]] && extra_args+=(--show-trace)

    if [[ $limit_resources == true ]]; then
        case ${host} in
            desktop)
                cpu_weight=20
                mem_max=16G
                extra_args+=(--max-jobs 4 --cores 4)
                ;;
            laptop)
                cpu_weight=20
                mem_max=6G
                extra_args+=(--max-jobs 2 --cores 2)
                ;;
            server)
                cpu_weight=20
                mem_max=6G
                extra_args+=(--max-jobs 2 --cores 2)
                ;;
            *)
                echo "${RED}No resource limits configured for host '${host}', running unrestricted.${NORMAL}"
                ;;
        esac
    fi

    if [[ $corrupted_db == true ]]; then
        # Repair always needs to activate now, so this ignores -b.
        [[ $boot_mode == true ]] && echo "${RED}Note: -c (repair) always activates now, ignoring -b.${NORMAL}"
        nh_cmd="sudo nixos-rebuild switch --repair --flake .#${host}"
    fi

    # Same flag works for both nh and nixos-rebuild, and must come before nh's "--".
    [[ $remote_build == true ]] && nh_cmd+=" --build-host ${build_user}@${build_ip}"

    if (( ${#extra_args[@]} > 0 )); then
        nh_cmd+=" -- ${extra_args[*]}"
    fi

    if [[ -n "$cpu_weight" ]]; then
        nh_cmd="systemd-run --user --scope -p CPUWeight=${cpu_weight} -p MemoryMax=${mem_max} -- ${nh_cmd}"
    fi

    # Prompt for the sudo password NOW, while the main terminal still has
    # focus, so shtris never grabs focus before you've had a chance to type it.
    start_sudo_keepalive
    start_shtris

    if ! eval "$nh_cmd"; then
        if systemctl is-failed --quiet home-manager-${username}.service 2>/dev/null; then
            echo -e "\n${RED}Home Manager failed — showing last 20 log lines${NORMAL}\n"
            journalctl -xe --unit home-manager-${username}.service -n 20 --no-pager || true
        fi
        exit 1
    fi

    stop_shtris
    stop_sudo_keepalive

    if [[ $boot_mode == true ]] && [[ $corrupted_db == false ]]; then
        echo -e "\n${GREEN}Staged for next boot${NORMAL} — reboot to activate this generation.\n"
    fi
}

# Pushes a repo and shows git's error if that fails
push_repo() {
    local output
    if ! output=$(git -C "$1" push -u origin main 2>&1); then
        echo -e "${RED}✗ Push failed${NORMAL} in $1:"
        print -r -- "$output"
        echo "The commit is saved. Fix the problem, then run: git -C $1 push"
        notify-send -e "Git push failed in $1" 2> /dev/null || true
        return 1
    fi
    echo -e "${GREEN}✓ Pushed${NORMAL} $1 to ${BLUE}origin/main${NORMAL}"
}

generation_label() {
    if [[ $boot_mode == true ]] && [[ $corrupted_db == false ]]; then
        echo "Generation staged (nh os boot), pending reboot"
    else
        nixos-rebuild list-generations 2>/dev/null | grep True | awk '{print "Generation", $1}' || echo "Generation unknown"
    fi
}

# nixos-config reads nixos-server from its GitHub mirror, so wait for the push to get there
wait_for_mirror() {
    local head=$(git -C "$server_dir" rev-parse HEAD)
    echo "Waiting for the GitHub mirror..."
    for attempt in {1..30}; do
        [[ $(git ls-remote "$server_mirror" refs/heads/main | cut -f1) == "$head" ]] && return 0
        sleep 2
    done
    echo -e "${RED}✗ GitHub does not have ${head:0:7} yet.${NORMAL} Check the repo's mirror settings on git.adambeattie.dev, then run my-install -S again."
    return 1
}

server_rebuild() {
    if [[ ! -d "$server_dir/.git" ]]; then
        echo "${RED}No clone at ${server_dir}.${NORMAL} Run: git clone https://git.adambeattie.dev/adam/nixos-server.git ${server_dir}"
        exit 1
    fi

    # -g: build the clone as it is, uncommitted changes included
    if [[ $skip_git == true ]]; then
        override_args=(--override-input server-config "path:${server_dir}")
        [[ $skip_install == false ]] && install
        return 0
    fi

    git -C "$server_dir" add -A
    if ! git -C "$server_dir" diff --cached --quiet; then
        [[ $no_check == false ]] && git -C "$server_dir" diff -U0 --cached
        if [[ $message == "" ]]; then
            echo "Please write a git commit message:"
            vared -p "" message
            if [[ $message == "" ]]; then
                echo "No message provided, exiting."
                exit 0
            fi
        fi
        message="${message:0:1:u}${message:1}"
        git -C "$server_dir" commit -qm "$message"
    fi

    # Pick up commits made on other devices
    git -C "$server_dir" pull --rebase
    push_repo "$server_dir" || exit 1

    [[ $skip_install == true ]] && return 0

    wait_for_mirror || exit 1
    nix flake update server-config
    install

    # Only the lock file is committed here, other edits in nixos-config are left alone
    if ! git diff --quiet HEAD -- flake.lock; then
        git commit -qm "${message:-Updated server-config}. Rebuilt ${host}: $(generation_label)" -- flake.lock
    fi
    push_repo "$PWD" || exit 1
}

pushd "/home/${username}/nixos-config"  > /dev/null

# 1. Check network FIRST (fail fast)
if ping -c 1 -W 2 1.1.1.1 > /dev/null 2>&1; then
    echo "Network connected, continuing..."
else
    echo "No network connection, exiting."
    popd > /dev/null
    exit 0
fi

if [[ $server_mode == true ]] && [[ $skip_install == false ]] && [[ $host != server ]]; then
    echo "${RED}-S rebuilds the server, so run it there (or add -s to only commit and push).${NORMAL}"
    popd > /dev/null
    exit 1
fi

# 1b. Work out the remote build host now (prompts if needed), before touching git
if [[ $skip_install == false ]]; then
    resolve_build_host
fi

# 2. Check git status
git fetch 2>&1 | grep -v "redirecting to" || true

if git status -uno 2>&1 | grep -q "Your branch is up to date with 'origin/main'."; then
    echo "Git is up to date, continuing..."
else
    if git status -uno 2>&1 | grep -q "Your branch is ahead of"; then
        echo "Git is ahead of origin, continuing..."
    elif [[ -z $(git status --porcelain) ]] && git merge-base --is-ancestor HEAD origin/main; then
        echo "Behind origin with no local changes, pulling..."
        pulled_from=$(git rev-parse HEAD)
        git pull --ff-only origin main
    else
        echo "Not up to date and there are local changes or commits, please pull, exiting."
        popd > /dev/null
        exit 0
    fi
fi

if [[ $server_mode == true ]]; then
    server_rebuild
    popd > /dev/null
    notify-send -t 2000 -e "Server update finished" --icon=check-filled 2> /dev/null || true
    exit 0
fi

# 3. Check for changes
git reset > /dev/null
if [[ $no_check == false ]] && [[ $skip_git == false ]] && [[ $skip_install == false ]] && [[ -z $pulled_from ]] && git diff --quiet '*'; then
    echo "No changes detected, exiting."
    popd > /dev/null
    exit 0
fi

# 4. Stage changes BEFORE building
git add .

# A pull with nothing of our own on top: build it, there is nothing to commit
if [[ -n $pulled_from ]] && git diff --cached --quiet; then
    skip_git=true
fi

echo # to account for no check
if [[ $no_check == false ]]; then
    git diff -U0 --cached '*'
    echo
fi

# 5. Get commit message (after confirming there are changes)
if [[ $message == "" ]] && [[ $skip_git == false ]]; then
    echo "Please write a git commit message:"
    vared -p "" message
    if [[ $message == "" ]]; then
        echo "No message provided, exiting."
        popd > /dev/null
        exit 0
    fi
fi

changes=$(git diff --cached --name-only | tr '\n' ' ')  # Use --cached to see staged changes

# Did anything under the hyprland module change? (checked now, while the diff is still staged)
hypr_changed=false
if [[ -n $(git diff --cached --name-only ${pulled_from:-HEAD} -- modules/home/hyprland) ]]; then
    hypr_changed=true
fi

# 6. Build the system
if [[ $skip_install == false ]]; then
    install
    echo

    # Hyprland config changed and the new generation is live: reload it.
    # Skipped for boot mode (not activated yet) or if Hyprland isn't running.
    if [[ $hypr_changed == true ]] && [[ $boot_mode == false || $corrupted_db == true ]]; then
        if command -v hyprctl &> /dev/null && [[ -n "$HYPRLAND_INSTANCE_SIGNATURE" ]]; then
            echo "Hyprland config changed, reloading Hyprland..."
            hyprctl reload || echo "${RED}hyprctl reload failed${NORMAL}"
            echo
        fi
    fi

    current=$(generation_label)
else
    echo
    echo "Skipping install..."
    echo

    current="skipped"
fi

# 7. Commit and push
if [[ $skip_git == false ]]; then
    message="${message:0:1:u}${message:1}" # Capitalize first character

    commit_output=$(git commit -m "${message}. Rebuilt ${host}: ${current}" 2>&1)
    commit_hash=$(echo "$commit_output" | grep -oP '\[\w+ \K\w+(?=\])')

    echo -e "${GREEN}✓ Committed ${BLUE}${commit_hash}${NORMAL}: ${message}: ${current}"

    push_repo "$PWD" || exit 1
fi

# 8. Optional AGS restart
if [[ $ags == true ]]; then
    echo "Restarting AGS"
    my-ags
fi

popd > /dev/null

notify-send -t 2000 -e "NixOS Rebuilt OK" --icon=check-filled
