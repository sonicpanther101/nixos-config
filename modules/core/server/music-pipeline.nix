# ─── Music pipeline: Lidarr hook + phone music + weekly iPod folder ──────
# Everything that happens to the library after Lidarr imports an album, plus the
# phone-sized copy of it and the weekly iPod folder. The scripts live in packages/
# (lidarr-hook.nix, music-fix.nix, phone-music-sync.nix, ipod-weekly.nix,
# server-scripts/music-permissions.nix).
#
# STEP 14 — Lidarr post-import hook (lyrics, ReplayGain, cover + artist images, and
#   no more "twenty one pilots" folders next to "Twenty One Pilots"). One-time, in the
#   Lidarr web UI (http://<lanIp>:8686/), after the rebuild:
#   a. Settings > Connect > + > Custom Script. Name: Pipeline hook. Path:
#        /run/current-system/sw/bin/lidarr-hook
#      Tick: On Import, On Upgrade, On Artist Add. Leave the rest off, press Test, Save.
#   b. Settings > Media Management > Tag Audio Files with Metadata: switch it off (or
#      "new downloads only"). The hook already adopts your library's spelling of the
#      artist tags, but then Lidarr isn't fighting your own tagging either. With it off
#      Soulseek files keep whatever tags the uploader gave them, often without an album
#      artist, so the hook now fills a missing one in (the artist Lidarr filed the album
#      under) for every format, and moves one of two files with the same track number to
#      the duplicates folder when their names only differ in capitalisation (a phone can't
#      hold both, that is what caused the sync conflicts).
#   Then, once, for the library you already have (run as the lidarr user so the state
#   and log files end up where the hook expects them):
#      sudo -u lidarr lidarr-hook --fix-case "/srv/data/Music/My Playlist"            # shows split folders
#      sudo -u lidarr lidarr-hook --fix-case "/srv/data/Music/My Playlist" --apply    # merges them
#      sudo -u lidarr lidarr-hook --sweep "/srv/data/Music/My Playlist" --dry-run     # what is missing
#      sudo -u lidarr lidarr-hook --sweep "/srv/data/Music/My Playlist"               # fill it in
#   And for what was already there before the hook existed:
#      sudo -u lidarr lidarr-hook --fix-albumartist "/srv/data/Music/My Playlist" --dry-run
#      sudo -u lidarr lidarr-hook --fix-albumartist "/srv/data/Music/My Playlist"
#      sudo -u lidarr lidarr-hook --fix-duplicates "/srv/data/Music/My Playlist"          # lists them
#      sudo -u lidarr lidarr-hook --fix-duplicates "/srv/data/Music/My Playlist" --apply
#   State (queue, log, needs_attention.tsv, the duplicates folder) is in /var/lib/music-pipeline,
#   a folder your user can write to as well. It used to be /var/lib/lidarr/.config/Lidarr/hook:
#   copy what is there across once, then delete the old folder:
#      sudo cp -an /var/lib/lidarr/.config/Lidarr/hook/. /var/lib/music-pipeline/
#      sudo chown -R lidarr:users /var/lib/music-pipeline ; sudo chmod -R g+rwX /var/lib/music-pipeline
#   Log: /var/lib/music-pipeline/hook.log.
#
#   `music-fix` (run it on the server, or `my-music-fix` from the PC, which logs in for you)
#   steps through what the hook couldn't finish by itself: lyrics that are only plain text or
#   weren't found, tracks that share a number (the whole album folder is listed, PgUp/PgDn
#   scrolls it), fake FLACs it kept, import jobs that crashed.
#   One screen per problem with a progress bar; arrow keys + Enter pick "Yes, fix it" (first
#   entry), another fix, "skip" or "never ask again". Things that fixed themselves are dropped.
#   The rest of the old music_pipeline that needs a yes/no is in there too (the hook lists
#   them after every import, step 6): censored words in lyrics (f***ing: it shows the lines it
#   would change), an album that spells its album artist / album / genre / year two ways (you
#   pick the spelling), and FLACs above 16-bit / 44.1 kHz (convert in place, each file checked
#   before it replaces the original, ReplayGain redone). For the library you already have, once:
#      sudo -u lidarr lidarr-hook --flag-review "/srv/data/Music/My Playlist" --dry-run
#      sudo -u lidarr lidarr-hook --flag-review "/srv/data/Music/My Playlist"
#   Permission denied in music-fix means something in the state folder was made by a process
#   with the wrong umask. music-pipeline-state-perms below repairs it on every rebuild/boot;
#   by hand: sudo systemctl start music-pipeline-state-perms
#   It can also do the work itself, with nothing to type (STEP 17): time plain lyrics line by
#   line with Whisper, draft lyrics from the audio, ask "translate this song?" yes/no and run
#   your translate_lyrics script on the local AI, and let you pick the right MusicBrainz
#   release when the automatic matching wasn't sure.
#
# STEP 15 — Phone music (about 100 GB: the albums you play most + the newest ones):
#   Every hour phone-music-sync picks whole albums by Last.fm play count and by date
#   added, and mirrors them as hard links (no extra disk space, same Artist/Year - Album
#   layout as the library) into ${dataDir}/PhoneMusic. Syncthing sends that folder to the
#   phone, so albums that fall out of the set are removed from the phone too. Lidarr
#   only ever sees Music/, which this never changes.
#   a. Last.fm: create a free API key at https://www.last.fm/api/account/create (any
#      name), make sure your Last.fm profile's listening activity is public, then:
#        sudo tee /var/lib/server-secrets/lastfm.env <<'EOF'
#        LASTFM_API_KEY=paste-the-key
#        LASTFM_USER=your-lastfm-username
#        EOF
#        sudo chmod 600 /var/lib/server-secrets/lastfm.env
#   b. Preview, then run it for real (it also runs on its own every hour):
#        sudo phone-music-sync --dry-run
#        sudo systemctl start phone-music-sync ; journalctl -u phone-music-sync -n 40
#      Runs that fail with "Permission denied" mean something in PhoneMusic isn't yours
#      (a folder made by a run with sudo, say). Before every run the service now resets
#      the owner of the folders there (never the files, they are links to the library),
#      and a folder it still can't write is reported without stopping the rest.
#   c. Phone (Syncthing): remove the old full "Music" folder (it is no longer shared
#      with the phone), accept the "Phone Music" share and set its type to Send & Receive
#      (it used to be Receive Only; see "Edits on the phone" below).
#   Edits on the phone: when you change a track on the phone (tags, lyrics, cover), Syncthing
#   sends the new file to the server, and phone-music-pull (every 10 minutes, and as part of
#   the hourly run) makes it the library file, keeping the library's old version for 30 days in
#   /var/lib/phone-music-sync/replaced. The newest copy wins: if the library file is newer (an
#   upgrade, lyrics the hook added) the phone's copy is replaced instead. Deleting or adding
#   files on the phone changes nothing in the library; the next run puts the folder back to
#   the selection, so only edits to tracks that are already there travel back.
#   Case: an Android phone can't tell Artist/ from artist/. The phone folder keeps the spelling
#   it already has, so renaming the capitalisation in the library no longer makes conflicts;
#   the new spelling reaches the phone once the album has left the selection and come back.
#   Size and mix are budgetGb and topShare in the phoneMusicSync call below (100 GB, 60% most
#   played, the rest newest). Last.fm albums are matched to folders by artist and album
#   name (case, accents, punctuation, the year prefix and "(Deluxe)" tails are ignored);
#   the dry run lists your most played Last.fm albums that found no folder, so you can
#   see if any need renaming. Plays only count if the phone player scrobbles to Last.fm.
#
# STEP 16 — iPod nano folder (950 MB of MP3, a different set of whole albums each time):
#   Each time `my-ipod-weekly` has put a set on the iPod, the server builds the next one:
#   ipod-weekly picks albums at random, leaving out any used in the last 8 sets, converts
#   them to MP3 (same ffmpeg settings and file names as my-ipod) and puts them in
#   ${dataDir}/IPodWeekly with a MANIFEST.tsv. Syncthing sends that folder to the
#   desktop (~/driveBig/IPodWeekly, receive only). No partial albums: an album is in whole or
#   not at all, and the size is checked on the converted files, rounded up to the iPod's
#   cluster size. Size and blacklist length are capMb and cooldownWeeks in the ipodWeekly call.
#   a. Syncthing on the desktop: accept the "iPod Weekly" share from the server (it is
#      declared in modules/home/syncthing.nix, so only the accept click is needed).
#   b. Preview or run it by hand (this picks a NEW set every time it is run):
#        sudo -u adam ipod-weekly --dry-run
#        sudo systemctl start ipod-weekly ; journalctl -u ipod-weekly -n 40
#   c. On the PC, with the iPod plugged in: `my-ipod-weekly`. It checks that Syncthing has
#      delivered the whole set, replaces the music on the iPod and rebuilds its database
#      (the same 3build_db.py step as my-ipod), then writes a marker into
#      ~/driveBig/IPodWeeklyRequest. Syncthing sends it to the server ("iPod Weekly Request"
#      folder, accept it on both sides once), ipod-weekly.path sees it and starts the build,
#      so the next set arrives while you work through this one. There is no weekly timer
#      any more; to build one by hand use the commands in b.
#      my-ipod itself is unchanged.
#
# STEP 17 — MusicBrainz, a local AI and Whisper do the metadata and lyric timing:
#   Every new album: mb-autotag finds the MusicBrainz release (from tags, a search, or if you
#   add an AcoustID key an audio fingerprint), scores it against your files and, when it is a
#   clear match, fixes title/artist/album/track numbers/IDs. A close call between editions is
#   settled by the local AI (Ollama), which can only CHOOSE between MusicBrainz's own candidates;
#   anything still unclear appears in music-fix with the best candidates. Every change is
#   written to an undo file in /var/lib/music-pipeline/mb_undo. Year and album artist are only
#   filled in when missing; files and folders are never renamed.
#   Every night 02:30: lyrics-align gives lyrics that only exist untimed a timestamp on every
#   line, by matching them to what Whisper hears (line by line, not word by word). A song it
#   can't follow is left alone and shows up in music-fix. After timing (or fetching) a song
#   with non-English lines, music-fix asks "translate?" and runs translate_lyrics on the AI.
#   a. First run only: the models download themselves: the AI model through services.ollama
#      (a few GB, the rebuild starts it in the background: journalctl -u ollama-model-loader)
#      and Whisper on its first use (about 500 MB for small, 1.5 GB for medium).
#   b. Change mbContact below to your real email address (MusicBrainz asks for one, so they
#      can contact you if a client misbehaves).
#   c. Optional but recommended: a free AcoustID key (acoustid.org, "register an application")
#      saved as /var/lib/music-pipeline/acoustid.key lets it identify albums by sound when the
#      tags are junk.
#   d. Library you already have, once, in the background (a few seconds per album; it remembers
#      what it did, so it can be stopped and started again):
#        sudo -u adam mb-autotag --sweep "/srv/data/Music/My Playlist" --dry-run | less   # preview
#        sudo systemctl start mb-autotag-sweep ; journalctl -fu mb-autotag-sweep
#      Albums it can't settle go on the music-fix list. Undo one album's changes:
#        mb-autotag --undo /var/lib/music-pipeline/mb_undo/<file>.json
#   e. Lyrics you already have untimed: `sudo systemctl start lyrics-align-queue` does the ones
#      the hook listed; `lyrics-align --sweep "/srv/data/Music/My Playlist"` does them all.
#   Hardware: the 7050 has no GPU, so the AI answers in tens of seconds and Whisper takes about
#   as long as the song (small) to three times that (medium). Fine overnight, so both run at
#   the lowest priority. If the server has 8 GB of RAM or less set ollamaModel to "qwen2.5:3b".
{ lib, config, pkgs-stable, username, ... }:
let
  inherit (import ./vars.nix) dataDir secretsDir domain;

  # The local AI and Whisper. ollamaModel is also what your translate_lyrics script uses.
  ollamaModel = "qwen2.5:3b";
  mbContact = "adam@${domain}";   # CHANGE ME to a real address: MusicBrainz requires one
  whisperCache = "/var/lib/lyrics-align/models";

  fixMusicPerms = pkgs-stable.callPackage ../../../packages/server-scripts/music-permissions.nix {
    musicDir = "${dataDir}/Music";
  };

  # The hook runs under Lidarr's umask (022), so folders it made in the state directory (the
  # duplicates folder) and in Whisper's model cache were closed to your user: music-fix then
  # failed with "Permission denied" when it moved a duplicate. The programs now set umask 002
  # themselves; this repairs what was already made. Not recursive over the library, only these.
  fixStatePerms = pkgs-stable.writeShellScript "fix-music-pipeline-state" ''
    set -eu
    for d in ${lidarrHookState} /var/lib/lyrics-align; do
      [ -d "$d" ] || continue
      ${pkgs-stable.coreutils}/bin/chgrp -R users "$d"
      ${pkgs-stable.findutils}/bin/find "$d" -type d -exec ${pkgs-stable.coreutils}/bin/chmod 2775 {} +
      ${pkgs-stable.findutils}/bin/find "$d" -type f -exec ${pkgs-stable.coreutils}/bin/chmod g+rw {} +
    done
  '';

  # Not inside Lidarr's own folder (that one is private to the lidarr user): music-fix runs as you
  lidarrHookState = "/var/lib/music-pipeline";
  lidarrHook = pkgs-stable.callPackage ../../../packages/lidarr-hook.nix {
    stateDir = lidarrHookState;
    lidarrDataDir = config.services.lidarr.dataDir;
    inherit mbContact ollamaModel;
  };
  musicFix = pkgs-stable.callPackage ../../../packages/music-fix.nix {
    stateDir = lidarrHookState;
    lidarrDataDir = config.services.lidarr.dataDir;
    inherit mbContact ollamaModel whisperCache;
    whisperModel = "medium";   # used when you pick Whisper from the menu; the nightly run uses small
  };
  mbAutotag = pkgs-stable.callPackage ../../../packages/mb-autotag.nix {
    stateDir = lidarrHookState;
    inherit mbContact ollamaModel;
  };
  lyricsAlign = pkgs-stable.callPackage ../../../packages/lyrics-align.nix {
    stateDir = lidarrHookState;
    inherit whisperCache;
    whisperModel = "small";
  };

  # Directories only, never files: the files in PhoneMusic are hard links to the library,
  # so a recursive chown would change the library's files too.
  fixPhoneMusicDirs = pkgs-stable.writeShellScript "fix-phone-music-dirs" ''
    ${pkgs-stable.findutils}/bin/find ${dataDir}/PhoneMusic -type d \
      -exec ${pkgs-stable.coreutils}/bin/chown ${username}:users {} + \
      -exec ${pkgs-stable.coreutils}/bin/chmod u+rwx,g+rwxs {} +
  '';

  phoneMusicSync = pkgs-stable.callPackage ../../../packages/phone-music-sync.nix {
    musicDir = "${dataDir}/Music";
    outDir = "${dataDir}/PhoneMusic";
    stateDir = "/var/lib/phone-music-sync";
    inherit secretsDir;
    budgetGb = "100";   # size of the phone copy
    topShare = "0.6";   # share of it filled with the most played albums first
  };

  ipodWeekly = pkgs-stable.callPackage ../../../packages/ipod-weekly.nix {
    musicDir = "${dataDir}/Music";
    outDir = "${dataDir}/IPodWeekly";
    stateDir = "/var/lib/ipod-weekly";
    capMb = "950";        # MiB the folder may hold
    cooldownWeeks = "8";  # an album is not picked again for this many weeks
  };
in {
  config = lib.mkIf config.my.isServer {
    # The local AI (Ollama) answers on 127.0.0.1:11434 and pulls its model on first start
    # CPU-only on purpose (the OptiPlex 7050 has no Nvidia GPU) and kept small:
    # one model in memory at a time, short context.
    services.ollama = {
      enable = true;
      package = pkgs-stable.ollama;
      host = "127.0.0.1";
      loadModels = [ ollamaModel ];
      environmentVariables = {
        OLLAMA_NO_CLOUD = "1";
        OLLAMA_NUM_PARALLEL = "1";
        OLLAMA_MAX_LOADED_MODELS = "1";
        OLLAMA_CONTEXT_LENGTH = "4096";
      };
    };

    systemd = {
      # Group-writable, so both the lidarr user (the hook) and you (music-fix) can use it
      tmpfiles.rules = [
        "d ${lidarrHookState} 2775 ${config.services.lidarr.user} users - -"
        # Whisper's downloaded models: written by the nightly run and by music-fix
        "d /var/lib/lyrics-align 2775 ${config.services.lidarr.user} users - -"
        "d ${whisperCache} 2775 ${config.services.lidarr.user} users - -"
      ];

      services = {
        # Runs as root before every Lidarr start and on boot/rebuild (see fixMusicPerms).
        # Skipped if the big drive isn't mounted.
        music-permissions = {
          description = "Make the Music folder group-writable for Lidarr";
          before = [ "lidarr.service" ];
          wantedBy = [ "multi-user.target" "lidarr.service" ];
          unitConfig.RequiresMountsFor = dataDir;
          serviceConfig = {
            Type = "oneshot";
            ExecStart = fixMusicPerms;
          };
        };

        # Runs as root on boot and on a rebuild (and by hand, see STEP 14): makes the state
        # folder and Whisper's model cache group-writable again. See fixStatePerms.
        music-pipeline-state-perms = {
          description = "Make the music pipeline's state folder group-writable";
          wantedBy = [ "multi-user.target" ];
          serviceConfig = {
            Type = "oneshot";
            ExecStart = fixStatePerms;
          };
        };

        # The hook queues each import and a detached worker does the slow part. If Lidarr
        # restarts mid-job (a rebuild, say) the job file is still in the queue; this picks
        # any such leftovers up every 15 minutes, and is skipped when the queue is empty.
        lidarr-hook-drain = {
          description = "Finish queued Lidarr hook jobs";
          startAt = "*:0/15";
          unitConfig = {
            RequiresMountsFor = dataDir;
            ConditionDirectoryNotEmpty = "${lidarrHookState}/queue";
          };
          serviceConfig = {
            Type = "oneshot";
            User = config.services.lidarr.user;
            Group = "users";
            UMask = "0002";
            Nice = 10;
            IOSchedulingClass = "idle";
            ExecStart = "${lidarrHook}/bin/lidarr-hook --worker";
          };
        };

        # Rebuilds the phone-sized copy of the library every hour (STEP 15). Runs as you
        # so Syncthing, which also runs as you, owns what it makes. Skipped quietly until
        # the Last.fm key file exists, and never prunes if Last.fm can't be reached.
        phone-music-sync = {
          description = "Pick the albums to sync to the phone";
          startAt = "hourly";
          after = [ "network-online.target" ];
          wants = [ "network-online.target" ];
          unitConfig = {
            RequiresMountsFor = dataDir;
            ConditionPathExists = "${secretsDir}/lastfm.env";
          };
          serviceConfig = {
            Type = "oneshot";
            User = username;
            Group = "users";
            UMask = "0002";
            Nice = 10;
            IOSchedulingClass = "idle";
            StateDirectory = "phone-music-sync";   # the lock and the backups of replaced library files
            LoadCredential = "lastfm.env:${secretsDir}/lastfm.env";   # root reads it, the service gets a copy
            # "+" = runs as root even though the service runs as you: repairs folders
            # something else (a run with sudo, say) left unwritable for you
            ExecStartPre = "+${fixPhoneMusicDirs}";
            ExecStart = "${phoneMusicSync}/bin/phone-music-sync";
          };
        };

        # Carries edits made on the phone back into the library (STEP 15). Needs no Last.fm key
        # and skips itself while the hourly run is busy.
        phone-music-pull = {
          description = "Pull edits made on the phone back into the library";
          startAt = "*:0/10";
          unitConfig.RequiresMountsFor = dataDir;
          serviceConfig = {
            Type = "oneshot";
            User = username;
            Group = "users";
            UMask = "0002";
            Nice = 10;
            IOSchedulingClass = "idle";
            StateDirectory = "phone-music-sync";
            ExecStartPre = "+${fixPhoneMusicDirs}";
            ExecStart = "${phoneMusicSync}/bin/phone-music-sync --pull-only";
          };
        };

        # The next iPod folder (STEP 16), started by ipod-weekly.path below. Converting ~1 GB
        # of MP3 takes a while, hence the low priority and the long timeout.
        ipod-weekly = {
          description = "Build the next iPod folder";
          unitConfig.RequiresMountsFor = dataDir;
          serviceConfig = {
            Type = "oneshot";
            User = username;
            Group = "users";
            UMask = "0002";
            Nice = 15;
            IOSchedulingClass = "idle";
            StateDirectory = "ipod-weekly";   # which albums were used in which week
            TimeoutStartSec = "6h";
            ExecStart = "${ipodWeekly}/bin/ipod-weekly";
          };
        };

        # Every night: time the lyrics the hook could only find untimed (STEP 17). Whisper on
        # the CPU is slow, so it takes whatever is left of the night at the lowest priority.
        lyrics-align-queue = {
          description = "Time plain lyrics line by line with Whisper";
          startAt = "02:30";
          serviceConfig = {
            Type = "oneshot";
            User = config.services.lidarr.user;
            Group = "users";
            UMask = "0002";
            Nice = 19;
            CPUSchedulingPolicy = "idle";
            IOSchedulingClass = "idle";
            TimeoutStartSec = "10h";
            ExecStart = "${lyricsAlign}/bin/lyrics-align --queue";
          };
        };

        # Started by hand (STEP 17 d): fix the tags of the whole existing library from MusicBrainz.
        # Remembers each finished album, so stopping and starting it again carries on.
        mb-autotag-sweep = {
          description = "Fix the existing library's tags from MusicBrainz";
          after = [ "ollama.service" ];
          unitConfig.RequiresMountsFor = dataDir;
          serviceConfig = {
            Type = "oneshot";
            User = config.services.lidarr.user;
            Group = "users";
            UMask = "0002";
            Nice = 15;
            IOSchedulingClass = "idle";
            TimeoutStartSec = "infinity";
            ExecStart = "${mbAutotag}/bin/mb-autotag --sweep \"${dataDir}/Music/My Playlist\"";
          };
        };
      };

      # `my-ipod-weekly` on the PC writes this file (Syncthing carries it here) once the
      # current set is on the iPod; that starts the build of the next one, no schedule.
      paths.ipod-weekly = {
        description = "Build the next iPod folder when the PC asks";
        wantedBy = [ "multi-user.target" ];
        pathConfig.PathChanged = "${dataDir}/IPodWeeklyRequest/next";
      };
    };

    # `lidarr-hook` and `music-fix` (STEP 14), `phone-music-sync` (STEP 15) and `ipod-weekly`
    # (STEP 16), `mb-autotag` and `lyrics-align` (STEP 17), for running by hand
    environment.systemPackages = [ lidarrHook musicFix phoneMusicSync ipodWeekly mbAutotag lyricsAlign ];
  };
}
