# nixos-server

Everything the home server runs, plus the packages and scripts only it uses
(`packages/`). The `nixos-config` flake imports it as the `server-config` input
and adds `inputs.server-config.nixosModules.default` to the `server` host.

## What the modules expect from the host

- `specialArgs`: `pkgs-stable`, `pkgs-unstable`, `username`, `inputs`
- the `my.isServer` option from `modules/core/system.nix`, set to `true` in
  `hosts/server/default.nix`

## Changing it

This repo lives on git.adambeattie.dev and is mirrored to GitHub. `nixos-config`
reads the GitHub copy, so the server can still rebuild while Forgejo is down.
Commit and push here, then on the server run `my-update server-config` and
`my-install`.

To try changes without pushing, run this from `nixos-config`:
`nixos-rebuild switch --sudo --flake .#server --override-input server-config path:$HOME/nixos-server`

`vars.nix` holds `slskdApiKey` and the domain, and this repo is public.
