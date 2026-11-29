# `mb-autotag` (STEP 17 in modules/core/server/music-pipeline.nix): fixes album tags from
# MusicBrainz, with the local AI choosing between close candidates. The hook runs it on every
# new album; this is the same code for the albums you already have (--sweep) and for undoing
# (--undo). The Python lives in ./music-pipeline.
{ lib, writeShellScriptBin, python3, chromaprint, stateDir, mbContact
, ollamaUrl ? "http://127.0.0.1:11434", ollamaModel ? "qwen2.5:3b" }:

writeShellScriptBin "mb-autotag" ''
  export PATH=${lib.makeBinPath [ chromaprint ]}:$PATH
  export MUSIC_PIPELINE_STATE=${stateDir}
  export MB_CONTACT=${lib.escapeShellArg mbContact}
  export OLLAMA_URL=${ollamaUrl}
  export OLLAMA_MODEL=${ollamaModel}
  [ -r ${stateDir}/acoustid.key ] && export ACOUSTID_API_KEY=$(cat ${stateDir}/acoustid.key)
  exec ${python3.withPackages (ps: [ ps.mutagen ps.requests ])}/bin/python \
    ${./music-pipeline}/mb_autotag.py "$@"
''
