# Phone music selection (STEP 15 in modules/core/server/music-pipeline.nix). The Python
# lives in ./phone-music-sync. budgetGb is the size of the phone copy, topShare how much of
# it goes to the most played albums first (the rest, and anything left over, goes to the
# newest albums). stateDir holds the lock shared by the hourly run and the 10-minute
# "pull edits back from the phone" run, and the 30-day backups of library files that a
# phone edit replaced.
{ lib, writeShellScriptBin, python3, findutils, musicDir, outDir, secretsDir, stateDir, budgetGb ? "100", topShare ? "0.6" }:

writeShellScriptBin "phone-music-sync" ''
  export PATH=${lib.makeBinPath [ findutils ]}:$PATH
  # The artist folders sit one level down, in Music/My Playlist/ (the Lidarr root folder)
  export PHONE_SYNC_MUSIC="${musicDir}/My Playlist"
  export PHONE_SYNC_OUT=${outDir}
  export PHONE_SYNC_BUDGET_GB=${budgetGb}
  export PHONE_SYNC_TOP_SHARE=${topShare}
  export PHONE_SYNC_ENV_FILE=''${PHONE_SYNC_ENV_FILE:-${secretsDir}/lastfm.env}
  export PHONE_SYNC_LOCK=''${PHONE_SYNC_LOCK:-${stateDir}/run.lock}
  export PHONE_SYNC_BACKUPS=''${PHONE_SYNC_BACKUPS:-${stateDir}/replaced}
  exec ${python3.withPackages (ps: [ ps.mutagen ])}/bin/python \
    ${./phone-music-sync}/phone_music_sync.py "$@"
''
