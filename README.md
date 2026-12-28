<div align="center">

<img src="data/icons/hicolor/512x512/apps/io.github.gnostiko.ready2rip.png" width="128" alt="Ready to Rip icon">

# Ready to Rip

Secure CD ripper

Ready to Rip copies audio CDs into your Music folder. Insert a disc, check the album details, and choose which tracks to rip.

Album and track information comes from MusicBrainz. Before ripping, you can pick a different release, correct any details, or replace the cover art.

</div>

<p align="center">
  <img src="data/screenshots/main.png" width="49%" alt="Ripping a CD">
  <img src="data/screenshots/track-details.png" width="49%" alt="Track credits">
</p>

## Features

- Three ripping modes: Secure, Recovery, and Burst.
- Drive sample-offset correction and AccurateRip verification.
- Lossless output in FLAC, ALAC, WavPack, WAV, or AIFF, with an optional MP3, AAC, Opus, or Ogg Vorbis copy.
- MusicBrainz metadata lookup, with editable album and track fields.
- Cover art, lyrics, and ReplayGain.
- Rip logs, CUE sheets, full disc images, hidden tracks, and data tracks from mixed-mode discs.

## Ripping modes

- **Secure** (default) verifies each track with AccurateRip or by reading it twice and comparing the results.
- **Recovery** works through scratched or damaged discs with error correction.
- **Burst** reads the disc once at full speed without error correction.

Failed tracks can be retried in the next mode. See the [ripping guide](docs/ripping-guide.md) for details.

## Install

<a href="https://flathub.org/apps/io.github.gnostiko.ready2rip">
  <img width="200" alt="Get it on Flathub" src="https://flathub.org/api/badge?locale=en">
</a>

Ready to Rip is available on [Flathub](https://flathub.org/apps/io.github.gnostiko.ready2rip):

```bash
flatpak install flathub io.github.gnostiko.ready2rip
```

AppImage, deb, and rpm builds for x86_64 and aarch64 are on the [Releases](https://github.com/gnostiko/ready2rip/releases) page.

```bash
# AppImage (needs glibc 2.43+, FUSE and drive access; bundles FFmpeg 9.1)
chmod +x ready2rip-…-x86_64.AppImage && ./ready2rip-…-x86_64.AppImage

# Debian / Ubuntu
sudo apt install ./ready2rip_…_amd64.deb

# Fedora (needs RPM Fusion's full ffmpeg for MP3)
sudo dnf install ./ready2rip-….x86_64.rpm
```

On ARM, use `aarch64` or `arm64` instead of `x86_64` or `amd64`.

## Documentation

- [Ripping guide](docs/ripping-guide.md) — Secure, Recovery, and Burst, AccurateRip, drive offset, and retrying failed tracks.
- [Formats and tagging](docs/formats-and-tagging.md) — Archive Format, Portable Copy, file names, cover art, lyrics, and tags.
- [Troubleshooting](docs/troubleshooting.md) — drive access, sample offset, lookup problems, and rip results.

## Build from source

Ready to Rip needs Python 3.11 or newer, PyGObject with GTK 4 and libadwaita, mutagen, Pillow, libcdio-paranoia, and `ffmpeg`.

```bash
# Fedora (use RPM Fusion's full ffmpeg for MP3)
sudo dnf install python3-gobject gtk4 libadwaita python3-mutagen python3-pillow \
  libcdio-paranoia ffmpeg

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 \
  python3-mutagen python3-pil cd-paranoia ffmpeg

# Run from the source tree
./run

# Install system-wide (needs meson, ninja and a C compiler)
meson setup build && meson compile -C build
sudo meson install -C build

# Build packages
./appimage/build-appimage.sh    # -> dist/*.AppImage
./packaging/build-deb-rpm.sh    # -> dist/*.deb and *.rpm
```

`build-appimage.sh` bundles the first `ffmpeg` on your `PATH`. Release builds fetch the pinned FFmpeg 9.1 with `appimage/fetch-ffmpeg.sh` first.

### Tests and checks

```bash
pip install ruff pytest
ruff check src tests
pytest -q
python3 .github/scripts/check_versions.py
meson test -C build --print-errorlogs
```

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
