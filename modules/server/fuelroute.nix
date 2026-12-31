# ─── fuelroute (cheapest fuel stop, counting your time) ──────────────────
# A web page for your phone: give it where you are and where you're going (or just
# where you are) and it lists a handful of fuel stations along the way, in driving
# order. You type in each one's current price (read them off Gaspy in c/L, e.g. 265.9), and
# it ranks them by what filling up really costs: the fuel itself, plus the time and
# petrol the detour takes, using your own value of time. Prices are typed in by hand,
# so there are no API keys. Stations and place names come from OpenStreetMap and routes
# from OSRM, all looked up by the server so the phone only sends and receives a few kB.
# Typed prices are remembered on the phone (not the server) so repeat trips need less
# typing. The web page listens on this machine only (127.0.0.1:8787), so nothing is
# exposed until STEP 17.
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
#   journalctl -u fuelroute -f                    what the web page is doing
# The terminal version asks for each station's price one by one (blank skips one).
# The station list for an area is cached for 6 hours.
{ lib, config, pkgs-stable, ... }:
let
  port = 8787;
  fuelroute = pkgs-stable.callPackage ./packages/fuelroute.nix { };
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
