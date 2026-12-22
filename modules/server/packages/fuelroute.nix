# Finds the fuel station that is cheapest once the detour time is priced in (see
# modules/server/fuelroute.nix). The Python lives in ./fuelroute and only uses
# the standard library. Installed as `fuelroute`, so `fuelroute Hamilton Taupo` works
# in a terminal and `fuelroute serve` starts the phone-friendly web page. Prices are typed
# in by hand, so it needs no API keys.
{ writeShellScriptBin, python3 }:

writeShellScriptBin "fuelroute" ''
  exec ${python3}/bin/python \
    ${./fuelroute}/fuelroute.py "$@"
''
