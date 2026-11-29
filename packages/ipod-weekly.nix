# Weekly iPod folder (STEP 16 in modules/core/server/music-pipeline.nix). Picks whole albums
# at random (skipping the ones used in the last cooldownWeeks weeks), converts them to MP3 and
# puts them in outDir, which Syncthing sends to the PC. capMb is the most the folder may hold,
# in MiB, counting every file rounded up to the iPod's 32 KiB cluster. The Python lives in
# ./phone-music-sync because it reuses that script's library scan.
{ lib, writeShellScriptBin, python3, ffmpeg-headless, findutils, musicDir, outDir, stateDir, capMb ? "950", cooldownWeeks ? "8" }:

writeShellScriptBin "ipod-weekly" ''
  export PATH=${lib.makeBinPath [ ffmpeg-headless findutils ]}:$PATH
  export IPOD_MUSIC="${musicDir}/My Playlist"
  export IPOD_OUT=${outDir}
  export IPOD_STATE=${stateDir}
  export IPOD_CAP_MB=${capMb}
  export IPOD_COOLDOWN_WEEKS=${cooldownWeeks}
  exec ${python3.withPackages (ps: [ ps.mutagen ])}/bin/python \
    ${./phone-music-sync}/ipod_weekly.py "$@"
''
