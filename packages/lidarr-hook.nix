# Lidarr post-import hook (STEP 14 in modules/core/server/music-pipeline.nix). The Python
# files live in ./music-pipeline; this gives them a Python with the libraries they need
# and ffmpeg for ReplayGain and the fake-FLAC check. The state dir (queue, log,
# needs_attention.tsv) is shared with `music-fix`, see music-pipeline.nix.
# mbContact goes into the User-Agent of every MusicBrainz request (their rules: a real
# email address or URL). ollamaUrl/ollamaModel is the local AI that settles close calls.
{ lib, writeShellScriptBin, python3, ffmpeg-headless, chromaprint, stateDir, lidarrDataDir
, mbContact, ollamaUrl ? "http://127.0.0.1:11434", ollamaModel ? "qwen2.5:7b" }:

writeShellScriptBin "lidarr-hook" ''
  export PATH=${lib.makeBinPath [ ffmpeg-headless chromaprint ]}:$PATH
  export MUSIC_PIPELINE_STATE=${stateDir}
  export LIDARR_CONFIG_XML=${lidarrDataDir}/config.xml
  export MB_CONTACT=${lib.escapeShellArg mbContact}
  export OLLAMA_URL=${ollamaUrl}
  export OLLAMA_MODEL=${ollamaModel}
  # optional AcoustID key (free, acoustid.org): identifies albums by sound when the tags are junk
  [ -r ${stateDir}/acoustid.key ] && export ACOUSTID_API_KEY=$(cat ${stateDir}/acoustid.key)
  exec ${python3.withPackages (ps: [ ps.mutagen ps.requests ps.pillow ps.numpy ])}/bin/python \
    ${./music-pipeline}/lidarr_hook.py "$@"
''
