{ inputs, pkgs-stable, ... } :
let
  nightLight = {
    dayStart = "0930";
    nightStart = "2100";
    fadeSeconds = 60;
    temperature = 5500;
    gamma = 80;
  };
  hyprland = inputs.hyprland.packages.${pkgs-stable.stdenv.hostPlatform.system}.hyprland;
in {

  systemd.user.services = {
    driveusb-symlink = {
      Unit = {
        Description = "Keep ~/driveUSB symlinked to the current USB drive";
        After = [ "graphical-session.target" ];
      };
      Service = {
        ExecStart = "${pkgs-stable.bash}/bin/bash ${./scripts/my-driveusb-symlink.sh}";
        Environment = "PATH=${pkgs-stable.inotify-tools}/bin:${pkgs-stable.coreutils}/bin:${pkgs-stable.findutils}/bin";
        Restart = "on-failure";
      };
      Install.WantedBy = [ "graphical-session.target" ];
    };
    hyprsunset-fade = {
      Unit = {
        Description = "Gradual day/night transitions for hyprsunset";
        After = [ "hyprsunset.service" ];
        PartOf = [ "hyprsunset.service" ];
      };
      Service = {
        ExecStart = "${pkgs-stable.bash}/bin/bash ${./scripts/my-hyprsunset-fade.sh} ${with nightLight; toString [ dayStart nightStart fadeSeconds temperature gamma ]}";
        Environment = "PATH=${hyprland}/bin:${pkgs-stable.coreutils}/bin";
        Restart = "on-failure";
      };
      Install.WantedBy = [ "hyprsunset.service" ];
    };
    waybar.Unit = {
      After = [ "pipewire.service" "pipewire-pulse.service" "wireplumber.service" ];
      Wants = [ "pipewire.service" "pipewire-pulse.service" "wireplumber.service" ];
    };
  };

  services = {

    # Auto-mounts USB drives on plug-in (e.g. the Ventoy drive used by
    # my-backup.sh) to /run/media/$USER/<LABEL>, with a tray icon and
    # unmount notifications.
    udiskie = {
      enable = true;
      tray = "auto";
      automount = true;
      notify = true;
    };

    # Notification Manager
    swaync = {
      enable = true;
      settings = {
        timeout = 5;
        notification-window-width = 300;
      };
    };
      
    # Screen shader, starts neutral and is driven by hyprsunset-fade
    hyprsunset = {
      enable = true;
      extraArgs = [ "--identity" ];
    };
  };
}
