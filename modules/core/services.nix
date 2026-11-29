{ lib, pkgs-unstable, pkgs-stable, username, config, ... } : {
  
  services = {

    # Bluetooth UI
    blueman.enable = true;

    # Lid switch and power button behaviour
    logind.settings.Login = {
      HandleLidSwitch = "suspend-then-hibernate";
      HandlePowerKey = "ignore";
      HandlePowerKeyLongPress = "poweroff";
    };

    # Auto login for hyprland startup
    displayManager.autoLogin = {
      enable = true;
      user = "${username}";
    };
  
    greetd = {
      enable = true;
      package = pkgs-unstable.greetd;

      settings = {
        default_session = {
          user = username;

          command = "start-hyprland";
        };
      };
    };

    # Configure keymap in X11
    xserver.xkb = {
      layout = "nz";
      variant = "";
    };

    # for cura: flatpak run com.ultimaker.cura
    # for jdownloader: flatpak run org.jdownloader.JDownloader
    flatpak = {
      enable = true;
    };
    
    # For nemo trash
    gvfs.enable = true;

    # Enables mounting removable drives (needed for udiskie automount, see modules/home/services.nix)
    udisks2.enable = true;

    # SSH, so other machines can offload builds to this one (see build-machine.nix)
    openssh = {
      enable = true;
      settings.PubkeyAuthentication = true;
    };

    # Syncthing
    syncthing = {
      openDefaultPorts = true; # Open ports in the firewall for Syncthing. (NOTE: this will not open syncthing gui port)
    };

    # NextDNS service with DoH
    nextdns = {
      enable = false;# true;
      arguments = [
        "-config" "79b668"           # Your NextDNS config ID
        "-cache-size" "10MB"         # Optional: local cache
        # "-use-hosts" "true"          # Optional: use /etc/hosts
      ];
    };

    tailscale = {
      enable = true;
      openFirewall = true;
    };

    udev.packages = [
      pkgs-stable.qmk-udev-rules
    ];

    # Add getty configuration for auto-login
    getty.autologinUser = "${username}";
  } // (lib.optionalAttrs config.my.isLaptop {

    upower = {
      enable = true;
      percentageLow = 20;
      percentageCritical = 5;
      percentageAction = 3;
      criticalPowerAction = "PowerOff";
    };

    auto-cpufreq = {
      enable = true;
      settings = {
        battery = {
          governor = "performance";
          turbo = "auto";
        };
        charger = {
          governor = "performance";
          turbo = "auto";
        };
      };
    };

    # Throttles CPU when it gets too hot
    thermald = {
      enable = true;
      configFile = ./thermal-conf.xml;
    };

    input-remapper.enable = true;
    
  }) // (lib.optionalAttrs config.my.hasNvidia {
    xserver.videoDrivers = ["nvidia"];  
  }) // (lib.optionalAttrs config.my.isHighPower {

    # Stop keypresses and mouse movement waking the machine from sleep.
    # The rules match DRIVER=="usb" (not DRIVERS=="usb"), which only matches actual
    # USB devices and not their interfaces (":1.0", ":1.1"), so no interface errors.
    udev = {
      extraRules = ''
        # Razer mouse (1532:00c5) - disable wake
        ACTION=="add", SUBSYSTEM=="usb", DRIVER=="usb", ATTRS{idVendor}=="1532", ATTRS{idProduct}=="00c5", ATTR{power/wakeup}="disabled"
        
        # Keychron V6 keyboard (3434:0361) - disable wake
        ACTION=="add", SUBSYSTEM=="usb", DRIVER=="usb", ATTRS{idVendor}=="3434", ATTRS{idProduct}=="0361", ATTR{power/wakeup}="disabled"
        
        # Disable ALL USB device wake by default (more aggressive approach)
        # Comment this out if it causes issues, but it may be needed
        ACTION=="add", SUBSYSTEM=="usb", DRIVER=="usb", ATTR{power/wakeup}="disabled"
        
        # Disable bluetooth wake (might be causing "early wake event")
        ACTION=="add", SUBSYSTEM=="bluetooth", ATTR{power/wakeup}="disabled"
      '';
      packages = [
        pkgs-unstable.openrgb
        pkgs-stable.qmk-udev-rules
      ];
    };

    sunshine = {
      enable = true;
      autoStart = true;
      capSysAdmin = true;   # needed for virtual display/input capture
      openFirewall = true;
      settings = {
        # Tailscale's 100.x addresses count as "wan" to Sunshine, so without these
        # the web UI and PIN pairing are refused from devices connecting over Tailscale
        origin_web_ui_allowed = "wan";
        origin_pin_allowed = "wan";
      };
    };

    ollama = lib.mkIf (config.my.isHighPower && !config.my.isServer) {
      enable = true;
      package = pkgs-stable.ollama-cuda;
      loadModels = [ "qwen2.5-coder:7b" "qwen3.6:35b-a3b-mtp-q4_K_M" ]; 
      environmentVariables = {
        OLLAMA_NO_CLOUD = "1";
        OLLAMA_KEEP_ALIVE = "1h";
        OLLAMA_NUM_PARALLEL = "1";
        OLLAMA_MAX_LOADED_MODELS = "2";
        OLLAMA_CONTEXT_LENGTH = "262144";
        OLLAMA_MAX_OUTPUT_TOKENS = "32768";
      };
    };
  });

  systemd.user.services.sunshine = {
    # Wait for the graphical session target
    wantedBy = [ "graphical-session.target" ];
    after = [ "graphical-session.target" ];
    
    serviceConfig = {
      # Gives the display server a brief moment to initialize outputs
      ExecStartPre = "${pkgs-stable.coreutils}/bin/sleep 3";
      Restart = "on-failure";
    };
  };
  
  boot.kernelModules = lib.mkIf config.my.isHighPower [ "i2c-dev" "i2c-piix4" ]; # "nouveau" ];
  users.groups.i2c.members = [ username ];

  # Terminal command correction, alternative to thefuck, written in Rust
  programs = {
    pay-respects = {
      enable = true;
      package = pkgs-stable.pay-respects;
      aiIntegration = lib.mkIf (config.my.isHighPower && !config.my.isServer) {
        locale = "en-nz";
        model = "qwen2.5-coder:7b";
        url = "http://127.0.0.1:11434/v1/chat/completions";
      };
      alias = "f";
    };

    zsh.enable = true;
  };
}
