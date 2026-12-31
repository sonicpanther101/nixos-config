{
  description = "Home server modules (Nextcloud, *arr, Forgejo, Jellyfin, ...)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

    # Mirrors Forgejo repos to GitHub (see STEP 13 in forgejo.nix)
    forgesync = {
      url = "github:lukaswrz/forgesync";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { forgesync, ... }: {
    nixosModules.default.imports = [
      forgesync.nixosModules.default
      ./default.nix
    ];
  };
}
