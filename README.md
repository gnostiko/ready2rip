<div align="center">

<img src="data/icons/hicolor/scalable/apps/io.github.gnostiko.ready2rip.svg" width="128" alt="Ready2Rip icon">

# Ready2Rip

Secure CD ripper

Ready2Rip lets you accurately rip audio CDs to lossless files with automatic metadata, cover art, lyrics, ReplayGain and more.

<a href="https://flathub.org/apps/io.github.gnostiko.ready2rip">
  <img width="200" alt="Get it on Flathub" src="https://flathub.org/api/badge?locale=en">
</a>

</div>

<p align="center">
  <img src="data/screenshots/main.png" width="49%" alt="Ready2Rip main window">
  <img src="data/screenshots/main-dark.png" width="49%" alt="Ready2Rip in dark style">
</p>

<details>
<summary><b>More screenshots</b></summary>

<p align="center">
  <img src="data/screenshots/track-details.png" width="49%" alt="Expanded track metadata">
  <img src="data/screenshots/preferences-ripping.png" width="49%" alt="Ripping preferences">
  <img src="data/screenshots/preferences-output.png" width="49%" alt="Output preferences">
  <img src="data/screenshots/main-narrow.png" width="24%" alt="Narrow window layout">
</p>

</details>

## Features

- **Lossless formats with an optional lossy copy.** FLAC, WAV, AIFF, WavPack or ALAC, plus MP3, AAC, Opus or Ogg Vorbis from the same rip.
- **Extensive tagging.** Automatic MusicBrainz lookup, search by disc ID or release URL, editable album and track fields, covers from the Cover Art Archive and iTunes, and lyrics as tags, `.lrc`/`.txt` files, or both.
- **Built for archivists.** Secure mode with Test & Copy, AccurateRip verification, rip logs, CUE sheets, full disc images, Hidden Track One Audio (saved as track 00) and mixed-mode data tracks.
- **Built for GNOME.** GTK 4 and libadwaita, with a layout that adapts down to narrow windows.

## Install

Install Ready2Rip from [Flathub](https://flathub.org/apps/io.github.gnostiko.ready2rip) with GNOME Software or KDE Discover, or from a terminal:

```bash
flatpak install flathub io.github.gnostiko.ready2rip
```

AppImage, deb and rpm builds for x86_64 and aarch64 are on the [Releases](https://github.com/gnostiko/ready2rip/releases) page.

<details>
<summary><b>AppImage, Debian / Ubuntu, Fedora</b></summary>

```bash
# AppImage (needs glibc 2.43+, FUSE and drive access; bundles FFmpeg 9.1)
chmod +x ready2rip-…-x86_64.AppImage && ./ready2rip-…-x86_64.AppImage

# Debian / Ubuntu
sudo apt install ./ready2rip_…_amd64.deb

# Fedora (needs RPM Fusion's full ffmpeg, see Troubleshooting)
sudo dnf install ./ready2rip-….x86_64.rpm
```

The AppImage bundles FFmpeg 9.1, so no separate host `ffmpeg` install is needed. Swap `x86_64`/`amd64` for `aarch64`/`arm64` on ARM. [Gear Lever](https://github.com/mijorus/gearlever) can add a menu entry for the AppImage and keep it updated.

</details>

## Usage

1. **Insert a CD.** Ready2Rip detects it and lists the tracks.
2. **Check the metadata.** If it picked the wrong release, search by disc ID or paste a MusicBrainz release URL.
3. **Rip.** Press Rip or <kbd>Ctrl</kbd>+<kbd>R</kbd>. Files go to your Music folder.

### Ripping Workflow

```mermaid
flowchart TD
    A[Insert Audio CD<br/>Detect TOC & drive offset] --> B[Metadata Lookup<br/>MusicBrainz, cover art & lyrics]
    B --> C[Extract & Verify<br/>Secure Test & Copy + AccurateRip]
    C --> D[Encode Archive Format<br/>FLAC, WAV, AIFF, WavPack, or ALAC]
    C -. Optional .-> E[Encode Portable Copy<br/>MP3, AAC, Opus, or Ogg Vorbis]
    D --> F[Tag & Analyze<br/>Metadata, artwork, lyrics & ReplayGain]
    E --> F
    F --> G[Organized Output<br/>Tracks + optional rip log, CUE & disc image]
```

<details>
<summary><b>Tips</b></summary>

- The first time you rip, or when you switch drives, Ready2Rip offers to measure your drive's sample offset. AccurateRip needs it, and you can also look it up on [AccurateRip's drive offset list](http://accuraterip.com/driveoffsets.htm).
- Files are named `{album_artist}/{dated_album}/{disc_folder}/{track:02d} - {title}` by default. `{disc_folder}` (CD1, CD2, and so on) is only added for multi-disc albums. You can pick a preset or write your own template in Preferences, with a live preview.

</details>

## Troubleshooting

- **No disc detected.** Make sure your user can access the drive, which usually means being in the `cdrom` group. For deb, rpm or source installs, also check that `cd-paranoia` is installed.
- **AppImage won't mount on Ubuntu 25.10 or later.** If you see `Permission denied`, run it with `--appimage-extract-and-run`, or allow the FUSE helper with `sudo aa-complain fusermount3`. On Debian and Ubuntu, FUSE comes from `sudo apt install fuse3`.
- **No MP3 on Fedora.** Fedora's stock `ffmpeg-free` can't encode MP3. Enable [RPM Fusion](https://rpmfusion.org/Howto/Multimedia) (the free repository is enough), then run `sudo dnf swap ffmpeg-free ffmpeg --allowerasing`.
- **Missing encoder.** This only matters for the format you picked. The deb and rpm use your distribution's `ffmpeg`. The AppImage bundles an LGPL FFmpeg 9.1 build from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds), and its license is in the image under `usr/share/licenses/ffmpeg/`.

<details>
<summary><b>Build from source</b></summary>

You need Python 3.11 or newer, PyGObject with GTK 4 and libadwaita, mutagen, Pillow, libcdio-paranoia (`cd-paranoia`, not classic Xiph `cdparanoia`), and `ffmpeg` with the `flac`, `libmp3lame`, `libopus`, `libvorbis`, `wavpack` and `alac` encoders. `cdrdao` is optional and adds INDEX 00 pregap detection.

```bash
# Fedora (use RPM Fusion's full ffmpeg for MP3)
sudo dnf install python3-gobject gtk4 libadwaita python3-mutagen python3-pillow \
  libcdio-paranoia ffmpeg

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 \
  python3-mutagen python3-pil cd-paranoia ffmpeg

# Run from the source tree, no build needed
./run

# Install system-wide or build packages (needs meson, ninja and a C compiler)
meson setup build && meson compile -C build
sudo meson install -C build
./appimage/build-appimage.sh    # -> dist/*.AppImage
./packaging/build-deb-rpm.sh    # -> dist/*.deb and *.rpm
```

`build-appimage.sh` bundles the first `ffmpeg` on your `PATH`. Release builds fetch the pinned FFmpeg 9.1 with `appimage/fetch-ffmpeg.sh` first.

</details>

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
