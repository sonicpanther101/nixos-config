{pkgs-stable, lib, isHighPower, ...}: let
in {
  home.packages = map (name: 
    pkgs-stable.writeScriptBin name (builtins.readFile ./${name}.sh)
  ) ([
    "my-install"
    "my-shutdown"
    "my-sleep"
    "my-lock"
    "my-dpms"
    "my-clean"
    "my-update"
    "my-icon-browser"
    "my-refresh"
    "my-sha256"
    "my-add-vscode-ext"
    "my-rwall"
    "my-dump"
    "my-screenrecording"
    "my-budgeting"
    "my-backup"
    "my-mpris-waybar"
    "my-player-art"
    "maxfetch"
    "my-syncthing-usb"
    "my-date-formatter"
    "my-promodoro"
    "my-weather"
    "my-github-contributions"
    "my-toggle-keyboard"
    "my-invert-monitor"
    "my-mirror-monitor"
    "my-driveusb-symlink"
    "my-hyprlock-pin"
    "my-ipod"
    "my-ipod-weekly"
    "my-music-fix"
    "my-send"
    "my-receive"
    "my-server"
  ] ++ lib.optionals isHighPower [
    "my-vm"
  ]);
}
