# Ready2Rip

Ready2Rip is a simple yet versatile CD ripper for Linux. It offers three modes of extraction (Secure, Normal and Burst) to fit your ripping needs, along with extensive metadata, AccurateRip, ReplayGain and archival features



![Ready2Rip main window](data/screenshots/main.png)



## Usage

Insert an audio CD. ready2rip should notice it and list the tracks. The first time (or when you switch drives) it will offer to measure the sample offset. AccurateRip is on by default, and in that case a rip will not start until the offset is set. You can run that from Settings later, or enter a value from [accuraterip.com/driveoffsets.htm](http://accuraterip.com/driveoffsets.htm).

Metadata is looked up automatically unless you turn that off. If it picks the wrong release, use Lookup, search by disc ID, or paste a MusicBrainz release URL. Album and track fields, and the cover, can all be edited.

Choose a format and rip mode in Settings, then press Rip (Ctrl+R). Files go under your output folder, which defaults to the XDG Music directory, usually `~/Music`. The default names look like:

```
{album_artist}/{dated_album}/{disc_folder}/{track:02d} - {title}
```

`{disc_folder}` is only added for multi-disc albums (CD1, CD2, and so on). Presets and a custom template are in Settings, along with how multiple artists are written (`semicolon`, `slash`, or `feat` in the artist field).

## Settings

The primary rip is always lossless: FLAC (default, compression level 5), WAV, AIFF, WavPack (default High), or ALAC. You can also encode a lossy copy of the same rip: MP3 (default V0), AAC (default 256 kbps CBR), Opus (default 160 kbps VBR), or Ogg Vorbis (default quality 5).

Rip mode defaults to Secure: secure paranoia with retries, plus a test-and-copy CRC check. Normal is a single paranoia pass with repair. Burst is `cd-paranoia -Z` (paranoia off), which is faster but not Secure-grade. Copy image, off by default, writes one continuous lossless file instead of per-track files. AccurateRip still checks each track in that mode, and the lossy "also encode" step is skipped. If you somehow still have a lossy format selected for the image, it falls back to FLAC.

Hidden Track One Audio (a longer, non-silent track-1 pregap, saved as track 00) and mixed-mode or CD-Extra data tracks (raw `.bin`) are on. A rip log and a CUE sheet are written in the album folder. AccurateRip verification is on. Strict Secure (fail the rip on database mismatches) and burst fallback after Secure retries fail are both off. Auto-rip and auto-eject are off. If a destination already exists, the default is to overwrite it; you can switch that to Ask, Skip existing, or Keep both.

MusicBrainz lookup is on. ReplayGain is written by default. Cover art comes from the Cover Art Archive and iTunes. It is embedded in the Additional Format at 600 px by default; embedding in the Main Format is off unless you turn it on, and `cover.jpg` in the album folder stays full resolution. Lyrics are off until you enable them, and then they are only saved with the Main Format (tags, `.lrc`/`.txt` sidecars, or both).

The optical device defaults to `/dev/sr0`.

## Install

Download the AppImage, deb, or rpm (x86_64 or aarch64) from the [Releases](https://github.com/gnostiko/ready2rip/releases) page.

### AppImage

```bash
chmod +x ready2rip-…-x86_64.AppImage   # or …-aarch64.AppImage
./ready2rip-…-x86_64.AppImage
```

You need a matching CPU arch, glibc 2.43 or newer (the image is built on Ubuntu 26.04), permission to use the optical drive (usually the `cdrom` group), FUSE (`fusermount3`), and a normal graphics stack. [Gear Lever](https://github.com/mijorus/gearlever) can add a menu icon and updates if you want that. On older hosts, use the deb or rpm, an earlier AppImage, or run from source.

The AppImage bundles its own FFmpeg 9.1 (an LGPL build from [FFmpeg-Builds](https://github.com/FFmpeg-Builds/FFmpeg-Builds)) with every encoder ready2rip uses, including the improved native AAC encoder. You do not need ffmpeg installed on the host, and a host ffmpeg is never used. The FFmpeg license is included in the image under `usr/share/licenses/ffmpeg/`.

On Debian or Ubuntu:

```bash
sudo apt install fuse3
```

If the image fails to mount with `Permission denied` on Ubuntu 25.10 or later, try:

```bash
./ready2rip-…-x86_64.AppImage --appimage-extract-and-run
```

Or, if AppArmor is blocking the FUSE helper: `sudo aa-complain fusermount3`.

### Debian / Ubuntu

```bash
sudo apt install ./ready2rip_…_amd64.deb   # or _arm64.deb
```

The deb and rpm use your distribution's `ffmpeg`, which is installed as a dependency.

### Fedora / RPM

```bash
sudo dnf install ./ready2rip-….x86_64.rpm   # or .aarch64.rpm
```
Fedora's stock ffmpeg (ffmpeg-free) has no libmp3lame encoder, so MP3 encoding will not work. Enable RPM Fusion (the free repository is enough) and swap to the full build:

```bash
sudo dnf swap ffmpeg-free ffmpeg --allowerasing
```
That is the command from RPM Fusion's [multimedia howto](https://rpmfusion.org/Howto/Multimedia).

## From source

You need Python 3.11 or newer, PyGObject with GTK 4 and libadwaita, mutagen, and Pillow. For the disc, ready2rip requires libcdio-paranoia (`cd-paranoia`); classic Xiph `cdparanoia` is not used. Encoding uses `ffmpeg` only; it must include the `flac`, `libmp3lame`, `libopus`, `libvorbis`, `wavpack`, and `alac` encoders (a standard build does). AAC uses FFmpeg's native `aac` encoder; on FFmpeg 9.1 or newer, ready2rip automatically uses its new VBR quality scale. ffmpeg is also used for ReplayGain. WAV is written directly and does not need an encoder. `cdrdao` is optional (INDEX 00 pregap detection). Meson, Ninja, and a C compiler are only required if you want to install or package it.

```bash
# Fedora
sudo dnf install python3-gobject gtk4 libadwaita python3-mutagen python3-pillow \
  libcdio-paranoia ffmpeg

# Debian / Ubuntu
sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 \
  python3-mutagen python3-pil cd-paranoia ffmpeg
```

On Fedora, install the full `ffmpeg` from RPM Fusion as shown above; `ffmpeg-free` cannot encode MP3.

Add `meson`, `ninja`, and a C compiler if you plan to install with Meson.
From the repo root:

```bash
./run
```

That starts the GTK app from the source tree. No Meson build is required.

To install system-wide, or to build packages:

```bash
meson setup build && meson compile -C build
sudo meson install -C build
```

```bash
./appimage/build-appimage.sh          # -> dist/*.AppImage
./packaging/build-deb-rpm.sh          # -> dist/*.deb / *.rpm
```

`build-appimage.sh` bundles whichever `ffmpeg` is first on your `PATH`. Release builds fetch the pinned FFmpeg 9.1 first with `appimage/fetch-ffmpeg.sh`; run that and put its output directory on your `PATH` to build the same way locally.

After a system install the command is `ready2rip`. There are no extra CLI flags; this is a desktop app.


## Notes

If the app cannot see a disc, check that `cd-paranoia` (libcdio-paranoia) is installed and that your user can access the drive (typically the `cdrom` group). A missing encoder only matters for the format you actually picked.

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
