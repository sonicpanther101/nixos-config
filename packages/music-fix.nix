# `music-fix` (STEP 14 in modules/core/server/music-pipeline.nix): a small terminal menu that
# steps through what the Lidarr hook could not finish by itself. The Python lives in
# ./music-pipeline next to the hook. It can run Whisper (to time lyrics line by line) and the
# local AI (translation, choosing between MusicBrainz releases) from the menu, so it carries
# faster-whisper too. whisperModel is the model used from the menu: bigger than the nightly
# run's, because here a person is choosing to wait for it.
{ lib, writeShellScriptBin, python3, ffmpeg-headless, chromaprint, stateDir, lidarrDataDir
, mbContact, ollamaUrl ? "http://127.0.0.1:11434", ollamaModel ? "qwen2.5:7b"
, whisperModel ? "medium", whisperCache }:

writeShellScriptBin "music-fix" ''
  export PATH=${lib.makeBinPath [ ffmpeg-headless chromaprint ]}:$PATH
  export MUSIC_PIPELINE_STATE=${stateDir}
  export LIDARR_CONFIG_XML=${lidarrDataDir}/config.xml
  export MB_CONTACT=${lib.escapeShellArg mbContact}
  export OLLAMA_URL=${ollamaUrl}
  export OLLAMA_MODEL=${ollamaModel}
  export MUSIC_FIX_WHISPER_MODEL=${whisperModel}
  export WHISPER_CACHE=${whisperCache}
  [ -r ${stateDir}/acoustid.key ] && export ACOUSTID_API_KEY=$(cat ${stateDir}/acoustid.key)
  exec ${python3.withPackages (ps: [ ps.mutagen ps.requests ps.pillow ps.numpy ps.faster-whisper ])}/bin/python \
    ${./music-pipeline}/music_fix.py "$@"
''
