# Finds the fuel station that is cheapest once the detour time is priced in (see
# modules/server/fuelroute.nix). The Python lives in ./fuelroute and only uses
# the standard library. Installed as `fuelroute`, so `fuelroute Hamilton Taupo` works
# in a terminal and `fuelroute serve` starts the phone-friendly web page. The Roadtrip
# API key is read from ${secretsDir}/roadtrip.env when that file is readable (use sudo).
{ writeShellScriptBin, python3, secretsDir }:

writeShellScriptBin "fuelroute" ''
  [ -r ${secretsDir}/roadtrip.env ] && { set -a; . ${secretsDir}/roadtrip.env; set +a; }
  exec ${python3}/bin/python \
    ${./fuelroute}/fuelroute.py "$@"
''
