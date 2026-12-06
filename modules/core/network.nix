{ host, lib, config, pkgs-stable, ... }: {
  networking = {
    hostName = host;
    networkmanager = {
      enable = true;
      # dns = "none"; # Let NextDNS control the DNS instead
    };
    # Wake on lan (set my.wakeOnLanInterface in the host's default.nix)
    interfaces = lib.optionalAttrs (config.my.wakeOnLanInterface != null) {
      ${config.my.wakeOnLanInterface}.wakeOnLan.enable = true;
    };
    # Point to local NextDNS proxy
    # nameservers = [ "127.0.0.1" "::1" ];
    nameservers = [ "1.1.1.1" "8.8.8.8" ];
    firewall = {
      enable = true;
      # Syncthing sync (22000), my-receive (47474)
      allowedTCPPorts = [ 22000 47474 ];
      # Syncthing sync (22000, QUIC) + local discovery (21027), plus wake on lan
      allowedUDPPorts = [ 22000 21027 ] ++ lib.optional (config.my.wakeOnLanInterface != null) 9;
    };
  };

  environment.etc."systemd/system-sleep/disable-acpi-wakeup.sh" = lib.mkIf config.my.isHighPower {
    mode = "0755";
    text = ''
      #!/bin/sh
      case "$1" in
        pre)
          ${pkgs-stable.util-linux}/bin/logger -t disable-acpi-wakeup "running, args: $*"
          for dev in PTXH XHC0; do
            if ${pkgs-stable.gnugrep}/bin/grep -q "^$dev[[:space:]].*enabled" /proc/acpi/wakeup; then
              echo "$dev" > /proc/acpi/wakeup
              ${pkgs-stable.util-linux}/bin/logger -t disable-acpi-wakeup "toggled $dev off"
            else
              ${pkgs-stable.util-linux}/bin/logger -t disable-acpi-wakeup "$dev already disabled or not found"
            fi
          done
          ;;
      esac
    '';
  };

  environment.etc."systemd/system-sleep/reload-rtw88.sh" = {
    mode = "0755";
    text = ''
      #!/bin/sh
      # Reload rtw88_8821ce after resume to work around wifi not
      # reassociating after long suspends.
      case "$1" in
        post)
          modprobe -r rtw88_8821ce
          sleep 1
          modprobe rtw88_8821ce
          ;;
      esac
    '';
  };
}
