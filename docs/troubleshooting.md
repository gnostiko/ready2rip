# Troubleshooting

## No disc detected

Make sure your user can access the drive, which usually means being in the `cdrom` group. For deb, rpm, or source installs, also check that `cd-paranoia` is installed.

If the window says **cd-paranoia Required**, a disc is in the drive but libcdio-paranoia was not found. On Debian or Ubuntu, install it with `sudo apt install cd-paranoia`. On Fedora, use `sudo dnf install libcdio-paranoia`. Then re-insert the disc or reopen Ready to Rip.

**No Audio CD Detected** means a disc is in the drive, but no audio tracks were found. Insert an audio CD.

**No disc drive connected** means no optical drive was found. Connect a drive and try again.

If more than one drive is connected, check **Disc Drive** in **Preferences › Ripping › Device**.

## Sample offset

If ripping stops with **Sample Offset Required**, **AccurateRip** is on and this drive has no measured sample offset. Detect the offset, or turn **AccurateRip** off in **Preferences › Ripping › Extraction**.

Use **Detect Sample Offset** in **Preferences › Ripping › Device**. Insert a popular store-bought audio CD. If detection fails, try a different store-bought CD, enter the offset manually, or use the listed offset when one is shown.

**Overread** shows **Not probed yet** until the offset is calibrated or the next rip runs. Overread is only used when the offset is not 0.

## AccurateRip and MusicBrainz

An AccurateRip mismatch, or a disc that is not in the database, is a warning. It does not fail the rip.

If the database cannot be reached, the lookup is an error, not a "not in database" result. The rip log records the lookup failure, and the rip is not archival OK. Check the network and rip again if you need the database check.

If MusicBrainz is unreachable, the toast says **Offline · MusicBrainz lookup skipped** or **Lookup failed**. You can still edit the album and track details yourself. If lookup is off, turn **MusicBrainz** on in **Preferences › Metadata › Lookup**. **Look Up Automatically** controls whether a newly detected disc is looked up.

**Find Release** (Ctrl+F) searches by artist and album, barcode, catalog number, or a MusicBrainz link.

Lookup results are cached per disc in `~/.cache/ready2rip/metadata`, or under `$XDG_CACHE_HOME/ready2rip/metadata` when that variable is set.

## Failed, truncated, or unverified tracks

- A Secure track that cannot be read cleanly is marked **Failed**. The rest of the disc continues unless **Stop Disc on Failed Track** is on.
- After Secure, retry those tracks with **Retry in Recovery**. After Recovery, retry them with **Retry in Burst**.
- **Recovery truncated** means Recovery saved less than the full track, but at least 90% of the expected length.
- With **Skip Existing**, a kept file that could not be checked again is unverified, and the rip is not archival OK.
- A data-track failure fails the rip. Turn **Data Tracks** off if you do not want those `.bin` files.

The rip log in the album folder has the per-track CRCs, AccurateRip results, and notes. Recovery logs **Spot-check positions** as `MM:SS` timestamps.

## Existing files

If **Existing Files** is **Ask** and files already exist, **Replace Existing Files?** appears before the rip starts. Cancel it and change **Existing Files** in **Preferences › Output › Destination** if you do not want to overwrite.

## Missing encoder

Encoding uses `ffmpeg`. A missing encoder only matters for the format you picked. The message names the encoder, for example that ffmpeg has no `libmp3lame` encoder, which MP3 needs.

The deb and rpm use your distribution's `ffmpeg`. The AppImage bundles an LGPL FFmpeg 9.1 build from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds), and its license is in the image under `usr/share/licenses/ffmpeg/`.

**No MP3 on Fedora.** Fedora's stock `ffmpeg-free` can't encode MP3. Enable [RPM Fusion](https://rpmfusion.org/Howto/Multimedia) (the free repository is enough), then run `sudo dnf swap ffmpeg-free ffmpeg --allowerasing`.

## AppImage

The AppImage needs glibc 2.43 or newer, FUSE, and access to the drive.

If it won't mount on Ubuntu 25.10 or later and you see `Permission denied`, run it with `--appimage-extract-and-run`, or allow the FUSE helper with `sudo aa-complain fusermount3`. On Debian and Ubuntu, FUSE comes from `sudo apt install fuse3`.

## Hidden tracks and mixed-mode discs

**Hidden Track** saves audible audio before track 1 as `00 - Hidden Track One Audio`. A normal two-second pause is not a hidden track. Mixed-mode discs do not get a hidden track from the area before the first audio track.

**Data Tracks** saves mixed-mode and CD-Extra data tracks as `trackNN.bin` beside the lossless files.
