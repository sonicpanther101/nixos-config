# Scrobbles the music that my-ipod and my-ipod-weekly copy onto the iPod (see
# scripts/my-scrobble.py). Plays are queued with made-up times spread over the
# following week; this hourly timer sends each one to Last.fm once its time has
# passed, because Last.fm refuses plays dated in the future.
# One-time setup: run `my-scrobble login`.
{ pkgs-stable, lib, ... }:
let
  scrobble = pkgs-stable.writeShellScriptBin "my-scrobble" ''
    export PATH=${lib.makeBinPath [ pkgs-stable.ffmpeg-headless ]}:$PATH
    exec ${pkgs-stable.python3}/bin/python3 ${./scripts/my-scrobble.py} "$@"
  '';
in {
  home.packages = [ scrobble ];

  systemd.user = {
    services.my-scrobble-flush = {
      Unit.Description = "Send due iPod scrobbles to Last.fm";
      Service = {
        Type = "oneshot";
        ExecStart = "${scrobble}/bin/my-scrobble flush --quiet";
      };
    };

    timers.my-scrobble-flush = {
      Unit.Description = "Hourly iPod scrobble flush";
      Timer = {
        OnCalendar = "hourly";
        Persistent = true;   # catch up after the PC was off
      };
      Install.WantedBy = [ "timers.target" ];
    };
  };
}
