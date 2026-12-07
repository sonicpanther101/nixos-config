# ─── Nextcloud ───────────────────────────────────────────────────────────
# Reachable at http://<lanIp>/ (port 80) and, once the tunnel is up, https://cloud.<domain>
#
# STEP 5 — Give Nextcloud its folders (one-time, after the first rebuild):
#   sudo nextcloud-occ app:enable files_external
#   sudo nextcloud-occ files_external:create /Music local null::null -c datadir=/srv/data/Music
#   sudo nextcloud-occ files_external:create /Soulseek local null::null -c datadir=/srv/data/slskd/downloads
#   sudo nextcloud-occ files_external:create /Downloads local null::null -c datadir=/srv/data/Downloads
#   sudo nextcloud-occ files_external:create /TV local null::null -c datadir=/srv/data/TV
#   sudo nextcloud-occ files_external:create /Movies local null::null -c datadir=/srv/data/Movies
#   Repeat for any other folder (e.g. /Kobo -> /srv/data/Kobo). Don't mount all of
#   /srv/data: Nextcloud's own config/ and data/ folders live at its root.
#   (Optional, so changes made by qBittorrent/Sonarr show up straight away:
#    sudo nextcloud-occ files_external:list   then for each mount id:
#    sudo nextcloud-occ files_external:option <id> filesystem_check_changes 1)
#
# STEP 6 — Calendar + Tasks (these replaced Radicale; the apps are installed and switched
#   on by the rebuild, nothing to click in the app store):
#   a. Open https://cloud.<domain>/ > Calendar and Tasks appear in the top bar.
#   b. For every device (phone, Thunderbird, ...) make its own app password in
#      Settings (your avatar, top right) > Personal > Security > Devices & sessions >
#      Create new app password. Use that instead of your real password, and delete it
#      there to cut a lost device off.
#   c. CalDAV address for every client: https://cloud.<domain>/remote.php/dav
#      (the same address works at home and away, Radicale was LAN-only).
#   d. The old Radicale data stays in /var/lib/radicale until you delete it yourself, so copy
#      anything you still want into Nextcloud first (Calendar > Settings > Import calendar
#      takes the .ics export of each old calendar).
#   Nextcloud's own Tasks screen has no way to *create* repeating tasks (it shows and keeps
#   ones made in Thunderbird or Tasks.org); use one of those for repeats.
{ lib, config, pkgs-stable, ... }:
let
  inherit (import ./vars.nix) lanIp dataDir secretsDir domain;
  cloudHost = "cloud.${domain}";
  nextcloud = pkgs-stable.nextcloud34;
in {
  config = lib.mkIf config.my.isServer {
    services.nextcloud = {
      enable = true;
      # Must be explicit: the default follows system.stateVersion (25.05),
      # which would pick the old nextcloud31 instead of the version pinned here.
      package = nextcloud;

      # Calendar + Tasks, installed from nixpkgs (pinned to this Nextcloud version) and
      # switched on automatically; replaces the separate Radicale service.
      extraApps = { inherit (nextcloud.packages.apps) calendar tasks; };
      extraAppsEnable = true;
      appstoreEnable = true;
      settings.recognize = {
        node_binary = "${pkgs-stable.nodejs}/bin/node";
        nice_binary = "${pkgs-stable.coreutils}/bin/nice";
      };

      hostName = cloudHost;   # also added to trusted_domains automatically
      https = true;           # Cloudflare handles TLS, the tunnel delivers plain http to nginx

      configureRedis = true;
      maxUploadSize = "16G";
      database.createLocally = true;

      config = {
        dbtype = "pgsql";
        adminuser = "admin";
        adminpassFile = "${secretsDir}/nextcloud-admin-pass";
      };

      settings = {
        default_phone_region = "NZ";
        files_external_allow_create_new_local = true;  # lets the admin UI add local folders too
        overwriteprotocol = "https";                   # links must be https even though the tunnel speaks http
        trusted_domains = [ lanIp ];                   # the domain is added automatically (hostName)
        trusted_proxies = [ "127.0.0.1" "::1" ];       # cloudflared connects from this machine
      };

      datadir = dataDir;
    };

    # Nextcloud (php-fpm runs as `nextcloud`) joins `users` so it can reach Music, the
    # downloads and the TV/Movies folders, which are group-writable for that group.
    users.users.nextcloud.extraGroups = [ "users" ];

    networking.firewall.allowedTCPPorts = [ 80 ];   # nginx
  };
}
