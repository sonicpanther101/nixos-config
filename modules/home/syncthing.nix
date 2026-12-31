{ username, host, isServer, config, lib, ... }:
let
  tailscaleIPs = {
    "Phone" = "100.100.161.108";
    "laptop-1" = "100.0.0.0";
    "laptop-2" = "100.0.0.0";
    "desktop" = "100.85.86.114";
    "server" = "100.73.104.32";
  };

  withTailscale = devices:
    lib.mapAttrs (name: dev:
      dev // {
        addresses = [ "tcp://${tailscaleIPs.${name}}:22000" ] ++ (dev.addresses or [ "dynamic" ]);
    }
  ) devices;
in {
  services.syncthing = {
    enable = true;
    # Force Syncthing to listen on a port likely to be open
    guiAddress = "127.0.0.1:8384"; 
    settings = {

      devices = withTailscale {
        "Phone" = { id = "U3WDNWK-4BIUXM4-OS5SUHL-EZEFTWT-22NIYE6-QEZ6YS5-5WNR7QW-DYRUKAH"; };
        "laptop-1" = { id = "K4TFO23-BFIJIKI-YCZVGVJ-HLHAEY7-6QJ2WHP-3QN6WJ3-DX74NUX-JNIVLAP"; };
        "laptop-2" = { id = "HHDHHNC-TBXSLRH-3ZMQ5WW-VVKJ42V-GVRJG76-VNSVHO3-INIDR5X-OWHGIAX"; };
        "desktop" = { id = "7LMWSE7-SIOJROW-CSVA53V-RM77RLA-GBU2T6H-GL6SYLW-UC32RBB-M3455QQ"; };
        "server" = { id = "RHARASO-HG4S4CR-QQ5WHUZ-HEOTLBE-GIGFCOL-B52R2NK-6HY6VAF-C4PGRQO"; };
      };
      
      folders = let
        deviceNames = builtins.attrNames config.services.syncthing.settings.devices;
        sharedDevices = builtins.filter (d: d != host) deviceNames;

        basePath = if host == "desktop" || host == "laptop-1" || isServer then
          "/home/${username}/driveBig"
        else
          "/home/${username}";
      in {
        "Books" = {
          id = "m7cg8-2a7jo";
          path = "${basePath}/Books/";
          devices = sharedDevices;
        };

        "Guitar" = {
          id = "zevcu-jzwwx";
          path = "${basePath}/Guitar/";
          devices = sharedDevices;
        };

        "Music" = {
          id = "csoaz-zgdyy";
          path = "${basePath}/Music/";
          # The phone gets the ~100 GB "Phone Music" selection below, not the whole library
          devices = builtins.filter (d: d != "Phone") sharedDevices;
          # On the server Lidarr also writes into this library, so don't let the
          # other devices' 0755 folders overwrite the group-writable ones here
          ignorePerms = isServer;
        };

        "Research Papers" = {
          id = "p2539-fht3j";
          path = "${basePath}/Research Papers/";
          devices = sharedDevices;
        };

        "Uni Notes" = {
          id = "aenix-pe2ge";
          path = "${basePath}/Uni Notes/";
          devices = sharedDevices;
        };

        "3D Printing" = {
          id = "styyq-wvf7b";
          path = "${basePath}/3D Printing/";
          devices = sharedDevices;
        };
      } // lib.optionalAttrs isServer {
        # Server only: the hard-linked, phone-sized copy of Music made by phone-music-sync
        # (see STEP 15 in music-pipeline.nix in nixos-server). Send & receive on purpose:
        # a track edited on the phone comes back here as a new file and phone-music-pull makes
        # it the library file. Nothing else the phone does can reach the library (deleting or
        # adding files there is undone by the next hourly run).
        "Phone Music" = {
          id = "phone-music-k3x9q";
          path = "${basePath}/PhoneMusic/";
          devices = [ "Phone" ];
        };
      } // lib.optionalAttrs (isServer || host == "desktop") {
        "Photos" = {
          id = "hgswm-3egyz";
          path = "${basePath}/Photos/";
          devices = builtins.filter (d: d == "desktop" || d == "server") sharedDevices;
        };

        # This week's iPod nano MP3s, built on the server by ipod-weekly (STEP 16 in
        # music-pipeline.nix in nixos-server) and copied onto the iPod by `my-ipod-weekly`.
        # Separate from ~/driveBig/IPod, the folder my-ipod uses for your own FLACs.
        "iPod Weekly" = {
          id = "ipod-weekly-w7p2d";
          path = "${basePath}/IPodWeekly/";
          type = if isServer then "sendonly" else "receiveonly";
          devices = builtins.filter (d: d == "desktop" || d == "server") sharedDevices;
        };

        # The other way round: `my-ipod-weekly` writes a marker file here once the set is on
        # the iPod, and the server's ipod-weekly.path unit then builds the next set.
        "iPod Weekly Request" = {
          id = "ipod-weekly-req-m4k8t";
          path = "${basePath}/IPodWeeklyRequest/";
          type = if isServer then "receiveonly" else "sendonly";
          devices = builtins.filter (d: d == "desktop" || d == "server") sharedDevices;
        };
      };
    };
  };
  # Server only: files and folders Syncthing creates come out group-writable, so
  # Lidarr (group `users`) can add albums to artist folders that arrived by sync
  systemd.user.services.syncthing.Service.UMask = lib.mkIf isServer "0002";
}
