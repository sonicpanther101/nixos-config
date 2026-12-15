# modules/server

Everything the home server runs, plus the packages and scripts only it uses
(`packages/`). Nothing in here points outside this folder, so it can be lifted
into its own repo without edits. The only file that imports it is `flake.nix`
(the `server` host), and `install.sh` adds it to any new host with Server: yes.

## What the modules expect from the host

- `specialArgs`: `pkgs-stable`, `pkgs-unstable`, `username`, `inputs`
- `inputs.forgesync` in the main flake (used by `forgejo.nix`)
- the `my.isServer` option from `modules/core/system.nix`, set to `true` in
  `hosts/server/default.nix`

## Moving it to its own repo

1. From the root of this repo, split the folder's history out and push it:

   ```bash
   git subtree split --prefix=modules/server -b server-only
   git push git@github.com:<you>/nixos-server.git server-only:main
   ```

   (`flake.nix` in this folder becomes the new repo's flake.)

2. In the main `flake.nix`, add the input:

   ```nix
   server-config.url = "github:<you>/nixos-server";
   ```

3. In the `server` host's `modules` list, replace `./modules/server` with
   `inputs.server-config.nixosModules.default`.

4. Delete `modules/server` from the main repo and in `install.sh` change the
   `./modules/server` line to the same input.

To work on it without pushing, run
`nixos-rebuild switch --flake .#server --override-input server-config path:../nixos-server`.

Host the new repo on GitHub (or anywhere that isn't the server itself): if it
lives only on the server's Forgejo, the server can't rebuild while Forgejo is down.

`vars.nix` holds `slskdApiKey` and the domain. Rotate the key before making the
repo public.
