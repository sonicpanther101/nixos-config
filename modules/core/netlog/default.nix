# ─── Network usage log: proof of who was (not) hogging the internet ───────
# Every 10 s this records how much this machine sent and received (internet and
# LAN separately) and the ping to the internet. A high ping means the line is
# congested; together with this machine's own speed at that moment it shows
# whether this machine could have been the cause.
#
#   netlog                        today, in 3 hour blocks
#   netlog yesterday afternoon
#   netlog tue 7pm-10pm
#   netlog 28/12 to 30/12
#   netlog week
#   netlog server yesterday       the server's log (run from the PC, over SSH)
#   netlog both yesterday         this machine, then the server
#   netlog help                   every way of picking a time
{ lib, config, pkgs-stable, ... }:
let
  # ─── The numbers to change ─────────────────────────────────────────────
  keepDays = 180;        # about 0.5 MB a day
  blockHours = 3;        # default block size in reports
  heavyDownMbit = 50;    # at or above either speed, this machine counts as "heavy"
  heavyUpMbit = 10;
  slowMs = 25;           # ping this far above normal = line congested (same as bulk-shaper)

  netlog = pkgs-stable.writeShellScriptBin "netlog" ''
    export PATH=${lib.makeBinPath (with pkgs-stable; [ nftables iputils ])}:$PATH
    export NETLOG_KEEP_DAYS=${toString keepDays}
    export NETLOG_BLOCK_HOURS=${toString blockHours}
    export NETLOG_HEAVY_DOWN=${toString heavyDownMbit}
    export NETLOG_HEAVY_UP=${toString heavyUpMbit}
    export NETLOG_SLOW_MS=${toString slowMs}
    exec ${pkgs-stable.python3}/bin/python ${./netlog.py} "$@"
  '';
in {
  config = lib.mkIf config.my.logNetwork {
    environment.systemPackages = [ netlog ];

    systemd.services.netlog = {
      description = "Log network usage and congestion";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        ExecStart = "${netlog}/bin/netlog run";
        LogsDirectory = "netlog";   # /var/log/netlog, readable by everyone
        Restart = "always";
        RestartSec = 10;
      };
    };
  };
}
