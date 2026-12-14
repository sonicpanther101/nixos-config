# ─── fuelroute (cheapest fuel stop, counting your time) ──────────────────
# A web page for your phone: give it where you are and where you're going (or just
# where you are) and it ranks nearby fuel stations by what filling up really costs:
# the fuel itself, plus the time and petrol the detour takes, using your own value of
# time. Prices come from PetrolSpy (crowdsourced, covers NZ), routes from OSRM and
# place names from OpenStreetMap, all looked up by the server so the phone only sends
# and receives a few kB. The web page listens on this machine only (127.0.0.1:8787),
# so nothing is exposed until STEP 17.
#
# STEP 17 — Open it from your phone (one-time, after the rebuild):
#   a. Tailscale admin console > DNS: make sure MagicDNS and HTTPS Certificates are on.
#   b. On the server:
#        sudo tailscale serve --bg 8787
#      It keeps running across reboots. `tailscale serve status` prints the address,
#      which looks like https://<server>.<tailnet>.ts.net
#   c. On the phone, with Tailscale connected, open that address and choose
#      "Add to Home screen". HTTPS matters: the phone only allows the 📍 location
#      button on https pages.
#   Only your own Tailscale devices can reach it. To use it without Tailscale, publish
#   it through the Cloudflare Tunnel like STEP 12 (fuelroute.<domain> -> HTTP
#   localhost:8787), and put a Cloudflare Access policy on it first, since otherwise
#   anyone could make your server do searches.
#
# On the server itself (or over SSH):
#   fuelroute Hamilton Taupo                      best stop on the way
#   fuelroute Hamilton                            one place: best stop for a round trip
#   fuelroute Hamilton Taupo -f diesel --tank 55 --have 12 --vot 45
#   fuelroute --help                              every option
#   fuelroute Hamilton Taupo --debug              prints a sample of the raw price feed
#   journalctl -u fuelroute -f                    what the web page is doing
# Prices older than 7 days are ignored, and price data is cached for 15 minutes.
{ lib, config, pkgs-stable, ... }:
let
  port = 8787;
  fuelroute = pkgs-stable.callPackage ../../../packages/fuelroute.nix { };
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
