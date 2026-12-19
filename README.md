<div align="center">

<img src="data/icons/hicolor/scalable/apps/io.github.gnostiko.ready2rip.svg" width="128" alt="Ready2Rip icon">

# Ready2Rip

A simple yet versatile CD ripper for Linux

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

Ready2Rip rips audio CDs to lossless files with three extraction modes (Secure, Normal and Burst), AccurateRip verification, MusicBrainz metadata, cover art, lyrics, ReplayGain and archival extras like rip logs, CUE sheets and disc images. It's built with GTK 4 and libadwaita, so it fits right in on GNOME.

## Features

- **Accurate rips.** Secure mode uses paranoia with retries and a test-and-copy CRC check, and every track is verified against AccurateRip.
- **Lossless first.** FLAC, WAV, AIFF, WavPack or ALAC, plus an optional lossy copy in MP3, AAC, Opus or Ogg Vorbis from the same rip.
- **Metadata.** Automatic MusicBrainz lookup, search by disc ID or release URL, and editable album and track fields.
- **Artwork and lyrics.** Covers from the Cover Art Archive and iTunes, and lyrics saved as tags, `.lrc`/`.txt` files, or both.
- **Archival extras.** Rip log, CUE sheet, Hidden Track One Audio (saved as track 00), mixed-mode data tracks and full disc images.
- **Flexible naming.** Folder and filename presets or your own template, with a live preview.

## Install

### Flathub (recommended)

Ready2Rip is on [Flathub](https://flathub.org/apps/io.github.gnostiko.ready2rip). Install it from GNOME Software or KDE Discover, or from a terminal:

```bash
flatpak install flathub io.github.gnostiko.ready2rip
flatpak run io.github.gnostiko.ready2rip
```

### Other packages

AppImage, deb and rpm builds (x86_64 and aarch64) are on the [Releases](https://github.com/gnostiko/ready2rip/releases) page.

<details>
<summary><b>AppImage</b></summary>

```bash
chmod +x ready2rip-…-x86_64.AppImage   # or …-aarch64.AppImage
./ready2rip-…-x86_64.AppImage
```

You need glibc 2.43 or newer (the image is built on Ubuntu 26.04), FUSE (`fusermount3`, from `sudo apt install fuse3` on Debian and Ubuntu) and access to the optical drive, usually through the `cdrom` group. [Gear Lever](https://github.com/mijorus/gearlever) can add a menu entry and handle updates.

The AppImage bundles its own FFmpeg 9.1, an LGPL build from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds), and never uses the host's ffmpeg. Its license is in the image under `usr/share/licenses/ffmpeg/`.

If the image fails to mount with `Permission denied` on Ubuntu 25.10 or later, run it with `--appimage-extract-and-run`, or allow the FUSE helper with `sudo aa-complain fusermount3`.

</details>

<details>
<summary><b>Debian / Ubuntu</b></summary>

```bash
sudo apt install ./ready2rip_…_amd64.deb   # or _arm64.deb
```

The deb uses your distribution's `ffmpeg`, which is installed as a dependency.

</details>

<details>
<summary><b>Fedora</b></summary>

```bash
sudo dnf install ./ready2rip-….x86_64.rpm   # or .aarch64.rpm
```

Fedora's stock `ffmpeg-free` can't encode MP3. Enable [RPM Fusion](https://rpmfusion.org/Howto/Multimedia) (the free repository is enough) and switch to the full build:

```bash
sudo dnf swap ffmpeg-free ffmpeg --allowerasing
```

</details>

## Usage

1. **Insert a CD.** Ready2Rip detects it and lists the tracks. The first time, or when you switch drives, it offers to measure your drive's sample offset. AccurateRip needs that offset before it can rip, and you can also look it up on [AccurateRip's drive offset list](http://accuraterip.com/driveoffsets.htm).
2. **Check the metadata.** Album and track details are looked up automatically. If it picks the wrong release, search by disc ID or paste a MusicBrainz release URL. Every field and the cover can be edited.
3. **Rip.** Press Rip or <kbd>Ctrl</kbd>+<kbd>R</kbd>. Files go to your Music folder by default:

```
{album_artist}/{dated_album}/{disc_folder}/{track:02d} - {title}
```

`{disc_folder}` (CD1, CD2, and so on) is only added for multi-disc albums.

## Preferences

- **Ripping:** drive and sample offset, rip mode, AccurateRip, burst fallback, disc image, hidden tracks, data tracks, auto-rip and auto-eject.
- **Output:** output folder, what to do with existing files, Archive Format and Portable Copy with quality, and folder and filename templates.
- **Metadata:** MusicBrainz lookup, artwork download and embedding, lyrics, and tags such as ReplayGain and how multiple artists are written.

## Build from source

You need Python 3.11 or newer, PyGObject with GTK 4 and libadwaita, mutagen, Pillow, libcdio-paranoia (`cd-paranoia`, not classic Xiph `cdparanoia`) and `ffmpeg` with the `flac`, `libmp3lame`, `libopus`, `libvorbis`, `wavpack` and `alac` encoders. `cdrdao` is optional and adds INDEX 00 pregap detection.

```bash
# Fedora (use RPM Fusion's full ffmpeg for MP3)
sudo dnf install python3-gobject gtk4 libadwaita python3-mutagen python3-pillow \
  libcdio-paranoia ffmpeg

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 \
  python3-mutagen python3-pil cd-paranoia ffmpeg
```

Run it straight from the source tree, no build needed:

```bash
./run
```

To install system-wide or build packages, add `meson`, `ninja` and a C compiler:

```bash
meson setup build && meson compile -C build
sudo meson install -C build

./appimage/build-appimage.sh    # -> dist/*.AppImage
./packaging/build-deb-rpm.sh    # -> dist/*.deb and *.rpm
```

`build-appimage.sh` bundles the first `ffmpeg` on your `PATH`. Release builds fetch the pinned FFmpeg 9.1 with `appimage/fetch-ffmpeg.sh` first.

## Troubleshooting

If Ready2Rip can't see a disc, make sure your user can access the drive, which usually means being in the `cdrom` group. When running from source or a deb or rpm, also check that `cd-paranoia` is installed. A missing encoder only matters for the format you picked.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
