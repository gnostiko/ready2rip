# Formats and tagging

Where files are written, how they are named, and which tags, artwork, and lyrics are saved.

## Output folder

**Preferences › Output › Destination › Output Folder** is your Music folder unless you choose another folder. **Existing Files** is described in the [ripping guide](ripping-guide.md#existing-files).

## Archive Format

**Archive Format** is the lossless copy. The default is FLAC.

| Format | Settings | File |
| --- | --- | --- |
| FLAC | **Compression**: 0 (Fastest), 3 (Fast), 5 (Default), 8 (Smallest) | `.flac` |
| ALAC | Lossless | `.m4a` |
| WavPack | **Compression**: Fast, Normal, High (Default), Very High | `.wv` |
| WAV | Uncompressed | `.wav` |
| AIFF | Uncompressed | `.aiff` |

All encoding is done by `ffmpeg`. The audio is not changed: no gain, EQ, fade, remix, or resampling.

FLAC, WavPack, ALAC, and AIFF files are decoded again and compared with the ripped audio. If the decoded audio does not match, the track fails and that output is removed.

## Portable Copy

**Portable Copy** is off by default. When it is on, the same rip also writes a smaller copy.

| Format | Settings | File |
| --- | --- | --- |
| MP3 (default) | V6, V4, V2, V0 (~245 kbps, default), or CBR 128, 192, 256, 320 kbps | `.mp3` |
| AAC | CBR 128, 192, 256 (default), 320 kbps, or VBR 3 (~200 kbps), VBR 5 (~270 kbps) | `.m4a` |
| Opus | 64, 96, 128, 160 (default), 192, or 256 kbps VBR | `.opus` |
| Ogg Vorbis | Q4, Q5 (~160 kbps, default), Q6, Q8, Q10 | `.ogg` |

**Location** can be:

- **Subfolder by Format** (default): a folder named `MP3`, `M4A`, `Opus`, or `Vorbis`.
- **Same Album Folder**: beside the archive files.
- **Custom Folder**: a folder you choose.

**Portable Copy** is unavailable while **Copy Image** is on.

## File and folder names

Open **Preferences › Output › File & Folder Naming**. Each of **Album Folder** and **Track Filename** has a **Preset**, and **Custom…** lets you build a template with the insert button. **Preview** shows the path a rip would use. A template that cannot be used is marked **Not Saved**, and the last good template stays in use.

Album folder presets:

- **Artist / (Date) - Album** (default): `{album_artist}/{dated_album}/{disc_folder}`
- **Artist / Album (Year)**
- **Artist / Album**

`{dated_album}` is `(YYYY-MM-DD) - Album` when the date is known, otherwise the album name. `{disc_folder}` is empty for a single-disc release and `CD1`, `CD2`, and so on for a multi-disc set.

Track filename presets:

- **01 - Title** (default): `{track:02d} - {title}`
- **01 - Artist - Title**: useful for compilations

The file extension is added automatically. A filename needs a track number or a title, and it cannot contain `/`.

Album folder items: Album Artist, Album, Date and Album, Year, Date, Genre, Label, Disc Number, Total Discs, Disc Folder, and New Subfolder.

Track filename items: Track Number, Title, Artist, Album Artist, Album, Year, Date, Genre, Disc Number, Total Discs, and Track Count.

## Cover art

**Download Artwork** is on by default, and so are both sources, **Cover Art Archive** and **iTunes**. The cover is saved at full size in the lossless album folder as `cover.jpg`, or `cover.png` when the image is a PNG. An existing `cover.jpg` or `cover.png` is left in place.

You can also drop an image onto the artwork, or use **Edit Cover** to search online, choose a file, or remove the cover.

- **Embed in Archive Format** is off by default. **Size** can be 300, 500, 600 (default), 800, 1000, or 1200 px.
- **Embed in Portable Copy** is on by default. **Size** can be 300, 500, 600 (default), or 800 px.

WAV and AIFF store an embedded cover in an ID3 chunk, which some players ignore.

## Lyrics

**Fetch Lyrics** is off by default. Lyrics come from LRCLIB and are saved with the **Archive Format** only.

**Save In** can be **Tags and Sidecar Files** (default), **Tags**, or **Sidecar Files**. Sidecar files are `.lrc` for synced lyrics and `.txt` for plain lyrics, next to each track.

## Tags

| Files | Tag type |
| --- | --- |
| FLAC, Ogg Vorbis, Opus | Vorbis comments |
| MP3, WAV, AIFF | ID3v2.4 |
| AAC and ALAC (`.m4a`) | MP4 atoms |
| WavPack | APEv2 |

**Tag Detail** is **Standard** by default. It writes title, artist, album, album artist, track and disc numbers with totals, genre, label, catalogue number, date, barcode, ISRC, compilation, composer, and style.

**Complete** adds release country, status, type, and disambiguation; MusicBrainz release, release group, recording, release track, artist, album artist, and disc IDs; original date and year; media; lyricist, conductor, producer, engineer, mixer, performer, ensemble, and orchestra; and work and movement fields.

**Sort Names** is on by default. It files artists by surname, such as "Mayer, John", without changing the displayed name. It works with both Tag Detail levels.

**ReplayGain** is on by default. Loudness is measured with the ReplayGain 2.0 reference of −18 LUFS, including true peak. Track gain is calculated while ripping, and album gain is written at the end.

**Ripper Tag** is on by default. It writes `ENCODED-BY` as `Ready to Rip` plus the version. `ENCODER` always records the codec tool and version.

AAC in `.m4a` also gets the gapless `iTunSMPB` tag, taken from the encoded file itself.

## Multiple artists

**Multiple Artists** controls tags and file and folder names. The default is **Separate Tags**.

| Choice | Artist tag | Also written |
| --- | --- | --- |
| **Separate Tags** | Each artist as its own `ARTIST` value | — |
| **Semicolon ;** | One `A; B; C` string | `ARTISTS` / `ALBUMARTISTS` |
| **feat. in Artist** | One `A feat. B & C` string; the title stays unchanged | `ARTISTS` / `ALBUMARTISTS` |
| **feat. in Title** | Primary artist only; guests are added to the title as `Title (feat. B & C)` | `ARTISTS` / `ALBUMARTISTS` |

Enter multiple artists separated by a semicolon.

## CUE sheets and rip logs

**Write CUE Sheet** and **Write Log** are both on by default.

For separate track files, the CUE sheet is named `Artist - Album.flac.cue` (the extension follows **Archive Format**). On a multi-disc release it is `CD1.cue`, `CD2.cue`, and so on. The sheet includes INDEX 00 pregaps and marks pre-emphasized tracks with `FLAGS PRE`. Hidden-track audio is linked as INDEX 00 of track 1. Data tracks are listed as binary files.

Copy Image writes a CUE sheet with the same base name as the image.

The rip log is named `Artist - Album (YYYY-MM-DD).log` in the album folder. A retry merges its results into the existing log. The log ends with a Rijndael-256 CBC checksum.
