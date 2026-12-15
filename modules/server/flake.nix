{
  description = "Home server modules (Nextcloud, *arr, Forgejo, Jellyfin, ...)";

  outputs = { ... }: {
    nixosModules.default = ./default.nix;
  };
}
