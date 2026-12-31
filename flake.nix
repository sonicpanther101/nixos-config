{
  description = "Sonicpanther101's nixos configuration";

  inputs = {
    nixpkgs-unstable.url = "github:NixOS/nixpkgs/nixos-unstable";
    nixpkgs-stable.url = "github:NixOS/nixpkgs/nixos-26.05";

    nur = {
      url = "github:nix-community/NUR";
      inputs.nixpkgs.follows = "nixpkgs-unstable";
    };

    erosanix = {
      url = "github:emmanuelrosa/erosanix";
      inputs.nixpkgs.follows = "nixpkgs-stable";
    };

    home-manager = {
      url = "github:nix-community/home-manager/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs-stable";
    };

    stylix = {
      url = "github:danth/stylix/release-26.05";
      inputs.nixpkgs.follows = "nixpkgs-stable";
    };

    catppuccin.url = "github:catppuccin/nix";

    hyprland.url = "github:hyprwm/Hyprland/v0.57.2";

    waybar-git = {
      url = "github:Alexays/Waybar/0.16.0";
      inputs.nixpkgs.follows = "nixpkgs-unstable";
    };

    split-monitor-workspaces = {
      url = "github:zjeffer/split-monitor-workspaces/v0.57.2";
      inputs.hyprland.follows = "hyprland";
    };

    hyprgrass = {
      url = "github:horriblename/hyprgrass/hl-0.57.2";
      inputs.hyprland.follows = "hyprland";
    };
    
    nixos-hardware.url = "github:NixOS/nixos-hardware/master";
    
    nix-index-database.url = "github:nix-community/nix-index-database";

    chaotic.url = "github:chaotic-cx/nyx/nyxpkgs-unstable";

    grub2-themes.url = "github:vinceliuice/grub2-themes";

    # The server's services, from the nixos-server repo (GitHub mirror of the copy on
    # git.adambeattie.dev, so the server can rebuild while Forgejo is down)
    server-config = {
      url = "github:sonicpanther101/nixos-server";
      inputs.nixpkgs.follows = "nixpkgs-unstable";
    };
  };

  outputs = { self, nixpkgs-unstable, nixpkgs-stable, ... } @ inputs:
  let
    username = "adam";
    system = "x86_64-linux";
    pkgs-unstable = import nixpkgs-unstable {
      inherit system;
      config = {
        allowUnfree = true;

        permittedInsecurePackages = [
          "qtwebengine-5.15.19"
        ];
      };
    };
    pkgs-stable = import nixpkgs-stable {
      inherit system;
      config = {
        allowUnfree = true;

        permittedInsecurePackages = [
          "ventoy-gtk3-1.1.12"
          "qtwebengine-5.15.19"
        ];
      };
    };
  in {
    nixosConfigurations = {
      desktop = nixpkgs-stable.lib.nixosSystem {
        inherit system;
        modules = [
          ./hosts/desktop
          inputs.grub2-themes.nixosModules.default
          inputs.stylix.nixosModules.stylix
          inputs.nix-index-database.nixosModules.default
          inputs.nur.modules.nixos.default
          inputs.chaotic.nixosModules.default
        ];
        specialArgs = {
          host = "desktop";
          inherit self inputs username pkgs-stable pkgs-unstable;
        };
      };
      laptop-1 = nixpkgs-stable.lib.nixosSystem {
        inherit system;
        modules = [
          ./hosts/laptop-1
          inputs.grub2-themes.nixosModules.default
          inputs.stylix.nixosModules.stylix
          inputs.nix-index-database.nixosModules.default
          inputs.nur.modules.nixos.default
          inputs.chaotic.nixosModules.default
          inputs.nixos-hardware.nixosModules.microsoft-surface-pro-intel
        ];
        specialArgs = {
          host = "laptop-1";
          inherit self inputs username pkgs-stable pkgs-unstable;
        };
      };
      laptop-2 = nixpkgs-stable.lib.nixosSystem {
      	inherit system;
        modules = [
          ./hosts/laptop-2
          inputs.grub2-themes.nixosModules.default
          inputs.stylix.nixosModules.stylix
          inputs.nix-index-database.nixosModules.default
          inputs.nur.modules.nixos.default
          inputs.chaotic.nixosModules.default
        ];
        specialArgs = {
          host = "laptop-2";
          inherit self inputs username pkgs-stable pkgs-unstable;
        };
      };
      server = nixpkgs-stable.lib.nixosSystem {
        inherit system;
        modules = [
          ./hosts/server
          inputs.server-config.nixosModules.default
          inputs.grub2-themes.nixosModules.default
          inputs.stylix.nixosModules.stylix
          inputs.nix-index-database.nixosModules.default
          inputs.nur.modules.nixos.default
          inputs.chaotic.nixosModules.default
        ];
        specialArgs = {
          host = "server";
          inherit self inputs username pkgs-stable pkgs-unstable;
        };
      };
    };
  };
}
