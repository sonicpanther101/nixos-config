# `lyrics-align` (STEP 17 in modules/core/server/music-pipeline.nix): times plain lyrics line by
# line with Whisper (faster-whisper on the CPU). Runs every night over the lyrics the hook
# could only find untimed; by hand: `lyrics-align --print FILE` to preview, `--sweep ROOT`
# for a whole library. The model is downloaded into whisperCache the first time it is used.
{ lib, writeShellScriptBin, python3, ffmpeg-headless, stateDir, whisperCache, whisperModel ? "small" }:

writeShellScriptBin "lyrics-align" ''
  export PATH=${lib.makeBinPath [ ffmpeg-headless ]}:$PATH
  export MUSIC_PIPELINE_STATE=${stateDir}
  export WHISPER_MODEL=''${WHISPER_MODEL:-${whisperModel}}
  export WHISPER_CACHE=${whisperCache}
  exec ${python3.withPackages (ps: [ ps.mutagen ps.faster-whisper ])}/bin/python \
    ${./music-pipeline}/lyrics_align.py "$@"
''
