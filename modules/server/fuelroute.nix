# ─── fuelroute (cheapest fuel stop, counting your time) ──────────────────
# A web page for your phone: give it where you are and where you're going (or just
# where you are) and it ranks nearby fuel stations by what filling up really costs:
# the fuel itself, plus the time and petrol the detour takes, using your own value of
# time. Prices come from Roadtrip (prices reported by Roadtrip drivers, covers NZ), routes
# from OSRM and place names from OpenStreetMap, all looked up by the server so the phone
# only sends and receives a few kB. The web page listens on this machine only
# (127.0.0.1:8787), so nothing is exposed until STEP 17.
#
# STEP 17a — Get a free Roadtrip API key (1,000 lookups a month) at
#   https://www.roadtripapp.com/developers, they email it within a day. Then:
#   echo 'ROADTRIP_API_KEY=rt_live_...' | sudo tee /var/lib/server-secrets/roadtrip.env
#   sudo chmod 600 /var/lib/server-secrets/roadtrip.env
#   and rebuild. Each search uses about one lookup per 25 km of route, plus a few to
#   check how old the prices are; results are cached for 30 minutes.
#
# STEP 17 — Publish it through the Cloudflare Tunnel (Cloudflare dashboard, no rebuild,
# same idea as STEP 12):
#   a. FIRST protect it: Zero Trust > Access > Applications > Add > Self-hosted for
#      fuelroute.<domain>, with a policy that allows only your email. Without this,
#      anyone who finds the address could make your server run searches. In the
#      application's settings, set the session duration to a month or so, so your
#      phone doesn't ask you to log in every time.
#   b. Then publish it: Zero Trust > Networks > Tunnels > your tunnel > Published
#      application routes > add fuelroute.<domain> -> HTTP localhost:8787.
#   c. On the phone, open https://fuelroute.<domain>, log in with the emailed code once,
#      then choose "Add to Home screen". HTTPS matters: the phone only allows the 📍
#      location button on https pages.
#   (Tailscale also works instead: `sudo tailscale serve --bg 8787` gives a private
#   https://<server>.<tailnet>.ts.net address.)
#
# On the server itself (or over SSH):
#   fuelroute Hamilton Taupo                      best stop on the way
#   fuelroute Hamilton                            one place: best stop for a round trip
#   fuelroute Hamilton Taupo -f diesel --tank 40 --have 10 --vot 45
#   fuelroute --help                              every option
#   fuelroute Hamilton Taupo --debug              prints a sample of the raw price feed
#   journalctl -u fuelroute -f                    what the web page is doing
# Prices older than 7 days are ignored, and price data is cached for 30 minutes.
{ lib, config, pkgs-stable, ... }:
let
  inherit (import ./vars.nix) secretsDir;
  port = 8787;
  fuelroute = pkgs-stable.callPackage ./packages/fuelroute.nix { inherit secretsDir; };
in {
  config = lib.mkIf config.my.isServer {
    environment.systemPackages = [ fuelroute ];

    systemd.services.fuelroute = {
      description = "fuelroute web page";
      wantedBy = [ "multi-user.target" ];
      wants = [ "network-online.target" ];
      after = [ "network-online.target" ];
      serviceConfig = {
        ExecStart = "${fuelroute}/bin/fuelroute serve --host 127.0.0.1 --port ${toString port}";
        EnvironmentFile = "-${secretsDir}/roadtrip.env";
        DynamicUser = true;
        Restart = "on-failure";
        RestartSec = "5s";
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        ProtectHome = true;
        PrivateTmp = true;
      };
    };
  };
}
