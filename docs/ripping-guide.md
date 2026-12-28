# Ripping guide

How Ready to Rip reads a disc, checks the result, and handles hidden tracks, data tracks, and disc images.

## Choosing a mode

Set **Ripping Mode** in **Preferences › Ripping › Extraction**.

| Mode | Reads | Best for |
| --- | --- | --- |
| **Secure** (default) | One fast read confirmed by AccurateRip, or Test & Copy | Discs in good condition. The only mode that can report Secure OK. |
| **Recovery** | One paranoia pass that skips unreadable spots | Scratched or damaged discs that Secure cannot read cleanly. |
| **Burst** | One pass with error correction off | The fastest read. Never reaches Secure OK. |

**Always Test & Copy** and **Stop Disc on Failed Track** appear only in Secure. **Per-Track Time Limit** appears only in Recovery.

| Mode | `cd-paranoia` flags |
| --- | --- |
| Secure | `--never-skip=40 -X -o 8 -e` |
| Recovery | `--never-skip=10 -o 4 -e` |
| Burst | `-Z -e` |

## Secure

Secure keeps a fast first read only when AccurateRip confirms it. The fast read is used only when all of these are true:

- **AccurateRip** is on.
- The drive's sample offset is calibrated.
- The disc is in the AccurateRip database.
- **Always Test & Copy** is off.
- **Copy Image** is off.

If the fast read does not match, it is discarded and Secure reads that track with Test & Copy. After three consecutive AccurateRip misses, the fast read is turned off for the rest of the disc.

Test & Copy reads the track twice and compares the CRC32 of the audio. Between the two reads, the drive cache is defeated by reading a distant part of the disc. If the reads disagree, Secure re-reads only the damaged sections. A section is repaired when at least two fresh reads agree. A failed or mismatched attempt is retried up to three more times, at 8x and then 4x.

Secure aborts a pass rather than skipping unreadable audio, and it requires the exact track length from the disc's table of contents.

A track that still fails is marked failed, and the rest of the disc continues. **Stop Disc on Failed Track** instead stops the rip after the first failed track. It treats extraction failures, Test & Copy CRC mismatches, and AccurateRip errors as failures. An AccurateRip mismatch is a warning, not a failed track.

## Recovery

Recovery reads each track once with paranoia error correction and skips unreadable spots instead of aborting. If a read fails, it tries again at 8x and then 4x.

**Per-Track Time Limit** can be **10 Minutes**, **20 Minutes** (default), **30 Minutes**, or **No Limit**.

Recovery accepts a track that is at least 90% of its expected length. A shorter track is marked **Recovery truncated**. The rip log lists **Spot-check positions** as track-relative `MM:SS` timestamps for heavily corrected areas, so you can listen to those spots.

## Burst

Burst reads each track once with paranoia disabled. It does no error correction. When **AccurateRip** is on, the result is still checked against the database.

## AccurateRip

**AccurateRip** is on by default. It checks each track against the AccurateRip database.

- A match is reported as **AccurateRip Verified**.
- A mismatch, or a disc that is not in the database, is recorded as a warning. It does not fail the rip.
- A lookup failure, such as no network, is different from "not in the database". If verification was requested and the lookup fails, the rip is not archival OK.

AccurateRip needs the drive's sample offset. If **AccurateRip** is on and the offset has not been measured, ripping stops with **Sample Offset Required**. Detect the offset, or turn **AccurateRip** off.

## Drive offset

Each drive keeps its own offset. Open **Preferences › Ripping › Device** and use **Detect Sample Offset**. The dialog asks for a popular store-bought audio CD. You can also choose **Enter Offset Manually**, or **Use Listed Offset** when the drive is in the offset list.

The same **Device** group shows **Disc Drive** and **Overread**. Overread is used only when the offset is not 0. If the drive cannot overread, the missing edge samples are filled with silence. AccurateRip skips the first and last five sectors, so that fill does not affect the checksum.

Offsets for many drives are also listed in [AccurateRip's drive offset list](http://accuraterip.com/driveoffsets.htm).

## Retrying failed tracks

After a Secure rip, failed tracks can be retried with **Retry in Recovery**. After a Recovery rip, they can be retried with **Retry in Burst**. Burst does not offer another retry. Copy Image does not offer a retry.

Only the affected tracks are read again. The results are merged into the existing files and the existing rip log. If **Show Rip Summary** is off, the same offer appears as **Retry Failed Tracks**.

## Existing files

**Preferences › Output › Destination › Existing Files** controls what happens when a destination file is already there. The default is **Overwrite**.

| Choice | Behavior |
| --- | --- |
| **Overwrite** | Replace the existing file. |
| **Ask** | If files already exist, ask **Replace Existing Files?** before the rip starts. **Overwrite** continues. **Cancel** leaves the files alone. |
| **Skip Existing** | Keep the existing file and do not read that track from the disc. |
| **Keep Both** | Write the new file beside the old one as `name (2).ext`, `name (3).ext`, and so on. |

With **Skip Existing**, an existing track is decoded and checked with AccurateRip when verification is on. If it cannot be re-verified, it is recorded as skipped and unverified, and the rip is not archival OK.

If **Portable Copy** is on, the primary file exists, and only the companion is missing, the companion is encoded from the existing primary instead of reading the disc again.

An existing data-track `.bin` is skipped only when its size matches the expected raw size. A failed data-track read does not replace a previous `.bin`.

## Hidden Track

**Hidden Track** is on by default. A standard two-second pause before track 1 is ignored. If the pause is longer than two seconds and contains audible audio, it is saved as track 00, named `00 - Hidden Track One Audio`. Track 1 always starts at its own start position.

On a mixed-mode disc, the first audio track is not track 1, so no hidden track is extracted.

## Data Tracks

**Data Tracks** is on by default. Data tracks on mixed-mode and CD-Extra discs are saved as raw 2352-byte `trackNN.bin` files in the lossless album folder, and they are listed in the CUE sheet. They are not copied into a Portable Copy folder. A failed data-track extract fails the rip.

## Copy Image

**Copy Image** writes the whole disc as one lossless file, using **Archive Format**, plus a matching CUE sheet when **Write CUE Sheet** is on. The image is named `Artist - Album`, or `CD1`, `CD2`, and so on for a multi-disc release.

In Secure, Copy Image always uses Test & Copy. It does not use the fast first read. **Portable Copy** is unavailable while Copy Image is on.

If **Hidden Track** is on and the disc has a hidden track, the image includes that audio, and the CUE sheet marks it as INDEX 00.

## Results

When **Show Rip Summary** is on, the summary shows the album, the result, and the elapsed time.

- **Rip Complete** — the rip finished.
- **Rip Finished with Warnings** — some tracks had read issues.
- **Rip Failed** — the body says how many tracks failed, or **Rip did not finish**.

Tracks that need attention are listed with a status such as **AccurateRip Verified**, **Secure**, **Recovered**, **Burst**, **Not verified**, or **Failed**. **Open Folder** opens the album folder.

The rip log, when **Write Log** is on, records the disc layout, drive, CRCs, AccurateRip results, and encoder settings. Its outcome line reports pass or fail, Secure OK, and DB verified. Secure OK means the rip used Secure mode without a burst extraction. DB verified means AccurateRip confirmed every checked track.
