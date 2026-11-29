# music-pipeline (Lidarr hook)

Copies of the files from the standalone `music_pipeline` folder that
`lidarr-hook` needs. `packages/lidarr-hook.nix` wraps `lidarr_hook.py` with a
Python that has mutagen, requests and Pillow, and ffmpeg on PATH.

| file | what it is |
|---|---|
| `lidarr_hook.py` | Lidarr custom-script entry point (and `--sweep` / `--fix-case`) |
| `lidarr_images.py` | non-interactive cover + artist image step |
| `lyrics_fetcher.py` | unchanged copy from music_pipeline |
| `replaygain.py` | unchanged copy from music_pipeline |
| `flac_check.py` | spots FLACs that are really transcoded MP3/AAC (spectral cutoff check) |
| `extra_fixes.py` | the stages of the standalone pipeline that need a yes/no, without the prompts: censored lyrics, one album with two tag spellings, FLACs above 16-bit/44.1 kHz. The hook lists them (step 6, or `lidarr-hook --flag-review ROOT`), `music-fix` asks |
| `soularr_gate.py` | runs Soularr with the fake-FLAC check before import, soft time-limited uploader bans, MP3 fallback that only upgrades to FLAC, and a failed-import denylist that expires (used by `packages/soularr.nix`) |

Keep `lyrics_fetcher.py` and `replaygain.py` in step with the originals if you
change them there.

Not copied on purpose: `capitalisation_fixer` and `musicbrainz_id_finder` (mb_autotag does both from
MusicBrainz), `lossless_checker` (flac_check), `image_fixer` (lidarr_images), `fix_tags`, `change_to_flac`,
`final_check` and `soulseek_gather_downloads` (Lidarr imports; files are never renamed behind its back),
`genre_tagger` (needs a Last.fm key the hook can't read yet).
