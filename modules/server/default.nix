# ─────────────────────────────────────────────────────────────────────────────
# SERVER SERVICES — Nextcloud (files, calendars, tasks), the *arr suite + qBittorrent, Forgejo (+ GitHub mirrors),
# slskd (Soulseek), Kiwix and Jellyfin, disk health alerts (smartd -> phone push),
# plus remote access (Cloudflare Tunnel, Tailscale, headless Sunshine) and a bandwidth
# limit that keeps qBittorrent and slskd from slowing down everyone else (bandwidth.nix)
#
# Imported only by the server host (see flake.nix), and still gated on
# `my.isServer = true` (hosts/server/default.nix).
#
# Reachable on the local network at:
#   Nextcloud    http://<lanIp>/        (port 80; use https://cloud.<domain> once the tunnel is up)
#   slskd        http://<lanIp>:5030/
#   Kiwix        http://<lanIp>:8080/
#   Jellyfin     http://<lanIp>:8096/   (from outside: over Tailscale, see STEP 10)
#   qBittorrent  http://<lanIp>:8081/
#   Prowlarr     http://<lanIp>:9696/
#   Sonarr       http://<lanIp>:8989/
#   Radarr       http://<lanIp>:7878/
#   Lidarr       http://<lanIp>:8686/
#   Shelfmark    http://<lanIp>:8084/   (books + audiobooks, searches through Prowlarr)
#   Forgejo      https://git.<domain> only (tunnel, see STEP 9)
#   fuelroute    https://fuelroute.<domain> only (tunnel, see STEP 17)
#
# From outside the house everything goes through the Cloudflare Tunnel, and the
# remote desktop (Sunshine/Moonlight) goes through Tailscale. See the server
# setup guide for the domain, tunnel and Sunshine steps.
#
# All the media folders live directly in /srv/data and share group `users`, so
# the same files are visible to qBittorrent, the *arr apps, slskd, Nextcloud
# and you:  Downloads/  TV/  Movies/  Music/  Books/  slskd/  kiwix/
#
# ONE-TIME SETUP — do this on the server BEFORE the first rebuild. The steps that
# belong to a single service live at the top of that service's file:
#   STEP 4 kiwix.nix | 5, 6 nextcloud.nix | 7, 8, 12 remote-access.nix
#   STEP 9, 13 forgejo.nix | 10 jellyfin.nix | 11 disk-health.nix | 14, 15 music-pipeline.nix
#   STEP 16 soularr.nix | 17 fuelroute.nix
#
# STEP 1 — Create the secrets directory and the files the services read:
#   sudo mkdir -p -m 700 /var/lib/server-secrets
#   echo 'choose-a-nextcloud-admin-password' | sudo tee /var/lib/server-secrets/nextcloud-admin-pass
#   sudo tee /var/lib/server-secrets/slskd.env <<'EOF'
#   SLSKD_SLSK_USERNAME=your-soulseek-username
#   SLSKD_SLSK_PASSWORD=your-soulseek-password
#   SLSKD_USERNAME=admin
#   SLSKD_PASSWORD=choose-a-web-ui-password
#   EOF
#   sudo chmod 600 /var/lib/server-secrets/*
#   (A Soulseek account is created just by logging in with a new name/password.)
#
# STEP 2 — Check lanIp in vars.nix matches this machine:
#   ip -4 addr show   (and give it a DHCP reservation in your router)
#
# STEP 3 — Rebuild:
#   my-install
#
# The cloudflared unit is skipped until its token file exists, so the first
# rebuild is safe without STEP 7.
# ─────────────────────────────────────────────────────────────────────────────
{ lib, config, username, ... }:
let
  inherit (import ./vars.nix) dataDir;
in {
  imports = [
    ./nextcloud.nix
    ./slskd.nix
    ./kiwix.nix
    ./jellyfin.nix
    ./arr.nix
    ./music-pipeline.nix
    ./soularr.nix
    ./forgejo.nix
    ./disk-health.nix
    ./remote-access.nix
    ./bandwidth.nix
    ./fuelroute.nix
  ];

  config = lib.mkIf config.my.isServer {

    # ─── Storage ─────────────────────────────────────────────────────────────
    # /home/<user> is private (0700), so system services can't read
    # ~/driveBig directly. Expose the same drive at /srv/data instead.
    # nofail + requires-mounts-for: if the drive is missing, the bind mount and
    # the services that need it are skipped instead of writing to the root disk.
    fileSystems.${dataDir} = {
      device = "/home/${username}/driveBig";
      fsType = "none";
      options = [
        "bind"
        "nofail"
        "x-systemd.requires-mounts-for=/home/${username}/driveBig"
      ];
    };

    # The shared media folders. Folders that belong to one service are created in
    # that service's file (kiwix, slskd, forgejo backups).
    systemd.tmpfiles.rules = [
      "d ${dataDir}/Music            2775 ${username} users -"
      "d ${dataDir}/PhoneMusic       2775 ${username} users -"
      "d ${dataDir}/IPodWeekly       2775 ${username} users -"
      "d ${dataDir}/Downloads        2775 ${username} users -"
      "d ${dataDir}/TV               2775 ${username} users -"
      "d ${dataDir}/Movies           2775 ${username} users -"
      "d ${dataDir}/Books            2775 ${username} users -"
      "d ${dataDir}/Photos           2775 ${username} users -"
      # Backups: owner-only, since dumps contain secrets
      "d ${dataDir}/backups          0700 ${username} users -"
    ];

    # ─── Sessions that outlive the SSH connection ────────────────────────────
    # An SSH login lands in the tmux session "main", so whatever is running
    # keeps going when the client closes or drops. Log in again to get it back.
    # `my-server <name>` opens (or resumes) a separate session called <name>, so
    # several terminal windows can each show a different task.
    programs = {
      tmux = {
        enable = true;
        historyLimit = 200000;
        keyMode = "vi";
        extraConfig = ''
          set -g mouse on

          # Bound in both key tables so it works whatever mode-keys is.
          # Scrolling (copy mode: mouse wheel, PageUp or Ctrl-b [).
          # K / J move 30 lines, the wheel moves 15 per notch (default 5).
          bind -T copy-mode-vi K send -N 30 -X scroll-up
          bind -T copy-mode-vi J send -N 30 -X scroll-down
          bind -T copy-mode-vi WheelUpPane select-pane \; send -N 15 -X scroll-up
          bind -T copy-mode-vi WheelDownPane select-pane \; send -N 15 -X scroll-down
          bind -T copy-mode WheelUpPane select-pane \; send -N 15 -X scroll-up
          bind -T copy-mode WheelDownPane select-pane \; send -N 15 -X scroll-down
          # Ctrl-b g, then a number: jump that many lines back from the bottom
          bind g command-prompt -p "lines back:" "copy-mode ; send -X goto-line %%"
          # Ctrl-b r: reload this config in the running tmux
          bind r source-file /etc/tmux.conf \; display "tmux config reloaded"
        '';
      };
      # Detaching (Ctrl-b d) also logs out. If tmux fails to start, the plain shell stays.
      zsh.interactiveShellInit = ''
        if [[ -n $SSH_TTY && -z $TMUX ]]; then
          tmux new-session -A -s main && exit
        fi
      '';
    };
  };
}
