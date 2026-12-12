# SPDX-License-Identifier: GPL-3.0-or-later
"""EncodeMixin methods for :class:`~ready2rip.rip.engine.RipEngine`."""

from __future__ import annotations

from ready2rip.rip._engine_shared import *  # noqa: F403

# NOTE: This mixin is composed onto RipEngine. Method bodies expect the full
# RipEngine attribute/helper surface (imports resolved in engine.py).


class EncodeMixin:
    def _missing_encoder(self, fmt: str) -> str | None:
        """Error text when ffmpeg cannot encode *fmt* (checked before a rip starts)."""
        return missing_encoder_message(fmt)

    def _destinations_for_track(
        self,
        job: RipJob,
        track_number: int,
        *,
        filename: str | None = None,
    ) -> list[EncodeDest]:
        """Resolve album folder + output path(s) for primary (+ optional also)."""
        formats = encode_format_list(
            job.encode_format,
            also_encode=job.also_encode,
            also_format=job.also_encode_format,
            # Copy Image stays a single lossless/container encode.
            allow_also=not job.copy_image,
        )
        layout = (job.also_encode_folder or 'format_subdir').strip().lower()
        also_root = (job.also_encode_directory or '').strip()
        use_custom_also = len(formats) > 1 and layout == 'custom_folder' and also_root
        # Format subfolders when sharing a root — also when ALAC + AAC would
        # both write ``.m4a`` into the same folder (same_folder clash).
        ext_clash = False
        if len(formats) > 1 and not use_custom_also:
            p_ext = self.EXTENSIONS.get(formats[0], '')
            s_ext = self.EXTENSIONS.get(formats[1], '')
            ext_clash = bool(p_ext) and p_ext == s_ext
        multi = (
            len(formats) > 1 and not use_custom_also and (layout == 'format_subdir' or ext_clash)
        )
        primary_base = Path(job.output_directory).expanduser().resolve()
        dests: list[EncodeDest] = []
        for i, enc_fmt in enumerate(formats):
            if enc_fmt not in self.EXTENSIONS:
                enc_fmt = 'flac'
            enc_ext = self.EXTENSIONS[enc_fmt]
            if i > 0 and use_custom_also:
                enc_base = Path(also_root).expanduser().resolve()
                folder_layout = 'same_folder'
            else:
                enc_base = primary_base
                if multi:
                    folder_layout = 'format_subdir'
                elif layout == 'same_folder' or use_custom_also:
                    folder_layout = 'same_folder'
                else:
                    # Unknown / empty custom path → keep both in the album folder.
                    folder_layout = 'same_folder'
            path_style = artist_style_for_container(
                job.artist_style,
                encode_format=enc_fmt,
                m4a_feat_artists=job.m4a_feat_artists,
            )
            meta_dir, templated = build_output_paths(
                base_dir=enc_base,
                album_folder_template=job.album_folder_template,
                filename_template=job.filename_template,
                album=job.album,
                track_number=max(1, track_number),
                extension=enc_ext,
                artist_style=path_style,
            )
            audio_dir = audio_dir_for_format(
                meta_dir,
                enc_fmt,
                folder_layout=folder_layout,
                multi_format=multi,
            )
            if filename:
                stem = Path(filename).name
                if stem.lower().endswith(enc_ext.lower()):
                    out_name = stem
                else:
                    # Strip a known audio suffix then apply this format's ext.
                    stem_path = Path(stem)
                    if stem_path.suffix.lower() in {
                        '.flac',
                        '.wav',
                        '.aiff',
                        '.aif',
                        '.wv',
                        '.mp3',
                        '.m4a',
                        '.opus',
                        '.ogg',
                    }:
                        out_name = f'{stem_path.stem}{enc_ext}'
                    else:
                        out_name = f'{stem}{enc_ext}'
                out_path = audio_dir / out_name
            else:
                out_path = audio_dir / templated.name
            dests.append(
                EncodeDest(
                    format=enc_fmt,
                    base_dir=enc_base,
                    album_dir=audio_dir,
                    out_path=out_path,
                    meta_dir=meta_dir,
                    primary=i == 0,
                )
            )
        return apply_existing_files_policy(dests, job.existing_files)

    def planned_audio_paths(self, job: RipJob) -> list[Path]:
        """Templated audio destinations (overwrite paths) for conflict checks."""
        probe = replace(job, existing_files='overwrite')
        paths: list[Path] = []
        seen: set[Path] = set()
        if probe.copy_image:
            for dest in self._destinations_for_track(probe, 1):
                key = dest.out_path
                try:
                    key = dest.out_path.resolve()
                except OSError:
                    pass
                if key in seen:
                    continue
                seen.add(key)
                paths.append(dest.out_path)
            return paths
        for track_no in probe.track_numbers:
            for dest in self._destinations_for_track(probe, int(track_no)):
                key = dest.out_path
                try:
                    key = dest.out_path.resolve()
                except OSError:
                    pass
                if key in seen:
                    continue
                seen.add(key)
                paths.append(dest.out_path)
        return paths

    def _ensure_destination_dirs(self, dests: list[EncodeDest]) -> None:
        """Create every destination album folder (and its base) up front."""
        for dest in dests:
            dest.base_dir.mkdir(parents=True, exist_ok=True)
            dest.meta_dir.mkdir(parents=True, exist_ok=True)
            dest.album_dir.mkdir(parents=True, exist_ok=True)

    def _encode_wav_to_destinations(
        self,
        wav_path: Path,
        dests: list[EncodeDest],
        job: RipJob,
        *,
        track_number: int,
        embed_art: EmbedArtworkSet,
        disc_track_count: int,
        retitle: str | None = None,
        write_cover: bool = True,
        tag_as_image: bool = False,
        on_progress: Callable[[int, str, Path], None] | None = None,
        on_activity: Callable[[str], None] | None = None,
    ) -> list[Path]:
        """Encode *wav_path* to the destination(s); return output paths in order.

        Tags and optional embedded art are applied after each encode. Folder
        cover is written once per album directory when missing. When
        *tag_as_image* is True, tags are album-level (no track/ISRC).
        """
        # Compressed encodes first so a final WAV dest can rename the temp.
        compressed = [d for d in dests if d.format != 'wav']
        wav_dests = [d for d in dests if d.format == 'wav']
        ordered = compressed + wav_dests
        outputs_by_dest: dict[int, Path] = {}
        n = max(1, len(ordered))
        covered: set[Path] = set()
        wav_left = len(wav_dests)

        for dest in ordered:
            dest.album_dir.mkdir(parents=True, exist_ok=True)
            dest.meta_dir.mkdir(parents=True, exist_ok=True)
            cover_dir = dest.meta_dir
            if (
                write_cover
                and job.save_cover_file
                and is_lossless_format(dest.format)
                and cover_dir not in covered
                and (
                    job.folder_artwork is not None
                    or job.artwork is not None
                    or job.artwork_lossless is not None
                )
                and not (cover_dir / 'cover.jpg').is_file()
                and not (cover_dir / 'cover.png').is_file()
            ):
                _prepare_artwork(job, cover_dir)
                covered.add(cover_dir)

        def _run_encode(dest: EncodeDest) -> EncodeDest:
            if self._cancelled:
                raise RuntimeError('Rip cancelled')
            self._encode(dest.format, wav_path, dest.out_path, job)
            return dest

        # Parallel primary + also-encode (read-only wav_path; tag serially after).
        if len(compressed) > 1:
            label = f'Encoding track {track_number}…' if track_number > 0 else 'Encoding…'

            def _enc_tick() -> None:
                if on_activity is not None:
                    on_activity(label)

            with ProgressPulse(_enc_tick):
                workers = min(len(compressed), 2)
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futs = {pool.submit(_run_encode, d): (i, d) for i, d in enumerate(compressed)}
                    try:
                        for fut in as_completed(futs):
                            if self._cancelled:
                                for pending in futs:
                                    pending.cancel()
                                raise RuntimeError('Rip cancelled')
                            dest = fut.result()
                            i, _ = futs[fut]
                            if on_progress is not None:
                                on_progress(i, dest.format, dest.out_path)
                    except Exception:
                        if self._cancelled:
                            pool.shutdown(wait=False, cancel_futures=True)
                        raise
        else:
            for dest in compressed:
                if on_progress is not None:
                    on_progress(0, dest.format, dest.out_path)
                label = (
                    f'Encoding track {track_number} to {dest.format.upper()}…'
                    if track_number > 0
                    else f'Encoding to {dest.format.upper()}…'
                )

                def _enc_tick(*, _label=label) -> None:
                    if on_activity is not None:
                        on_activity(_label)

                with ProgressPulse(_enc_tick):
                    _run_encode(dest)

        for i, dest in enumerate(ordered):
            if on_progress is not None and dest.format == 'wav':
                on_progress(i, dest.format, dest.out_path)
            if dest.format == 'wav':
                wav_left -= 1
                place_wav_output(wav_path, dest.out_path, move=wav_left == 0)

            # Always tag after encode so Encoder / Encoded by land even without
            # a metadata lookup (placeholder album keeps titles sane).
            album_for_tags = job.album or AlbumMetadata(
                title='Unknown Album',
                artist='Unknown Artist',
            )
            total_for_tags = (
                len(album_for_tags.tracks) if album_for_tags.tracks else disc_track_count
            )
            lyrics_on = (
                bool(job.embed_lyrics)
                and job.album is not None
                and is_lossless_format(dest.format)
                and not tag_as_image
            )
            write_lyrics_tags = lyrics_on and lyrics_mode_writes_tags(job.lyrics_save_mode)
            write_lyrics_files = lyrics_on and lyrics_mode_writes_sidecar(job.lyrics_save_mode)
            self._tags.write_album_tags(
                dest.out_path,
                album_for_tags,
                track_number,
                total_tracks=total_for_tags or None,
                artist_style=job.artist_style,
                m4a_feat_artists=job.m4a_feat_artists,
                image=tag_as_image,
                encoder=encoder_tag_for_format(dest.format),
                encoded_by=(ripper_tag_value() if job.add_ripper_tag else None),
                embed_lyrics=write_lyrics_tags,
                tag_detail=str(getattr(job, 'tag_detail', 'standard') or 'standard'),
                sort_names=bool(getattr(job, 'write_sort_names', True)),
            )
            if write_lyrics_files and track_number > 0 and job.album is not None:
                write_lyrics_sidecar(
                    dest.out_path,
                    track_meta_for(job.album, track_number),
                )
            if retitle and not tag_as_image:
                _retag_title(dest.out_path, retitle, track_number=track_number)
            art = embed_art.for_format(dest.format, job)
            if art is not None:
                self._tags.embed_artwork(dest.out_path, art.data, art.mime)
            outputs_by_dest[id(dest)] = dest.out_path
            log.info(
                'Encoded %s → %s (%s/%s)',
                dest.format,
                dest.out_path,
                i + 1,
                n,
            )
        return [outputs_by_dest[id(d)] for d in dests]

    def _encode(self, fmt: str, wav_path: Path, out_path: Path, job: RipJob) -> None:
        """Encode with stock encoder presets; PCM is not pre-processed."""
        if out_path.exists():
            out_path.unlink()

        if fmt == 'flac':
            self._run(
                flac_encode_argv(wav_path, out_path, job.flac_compression),
                what='ffmpeg flac',
            )
        elif fmt == 'mp3':
            self._run(
                mp3_encode_argv(wav_path, out_path, job.mp3_quality),
                what='ffmpeg mp3',
            )
        elif fmt == 'aac':
            quality = job.aac_quality or (
                f'cbr{int(job.aac_bitrate)}' if job.aac_bitrate else 'cbr256'
            )
            self._run(
                aac_encode_argv(wav_path, out_path, quality),
                what='ffmpeg aac',
            )
        elif fmt == 'opus':
            self._run(
                opus_ffmpeg_argv(wav_path, out_path, job.opus_bitrate),
                what='ffmpeg opus',
            )
        elif fmt == 'vorbis':
            self._run(
                vorbis_encode_argv(wav_path, out_path, job.vorbis_quality),
                what='ffmpeg vorbis',
            )
        elif fmt == 'aiff':
            self._run(
                aiff_encode_argv(wav_path, out_path),
                what='ffmpeg aiff',
            )
        elif fmt == 'wavpack':
            self._run(
                wavpack_ffmpeg_argv(wav_path, out_path, job.wavpack_compression or 'high'),
                what='ffmpeg wavpack',
            )
        elif fmt == 'alac':
            self._run(
                alac_encode_argv(wav_path, out_path),
                what='ffmpeg alac',
            )
        else:
            raise RuntimeError(f'Unsupported encode format: {fmt}')

        if not out_path.is_file() or out_path.stat().st_size < 100:
            raise RuntimeError(f'Encoder produced no output: {out_path}')

        if fmt in VERIFIED_LOSSLESS_FORMATS:
            self._verify_lossless_encode(fmt, wav_path, out_path)

    def _pcm_md5(self, path: Path, *, what: str) -> str:
        """MD5 of *path* decoded to s16le PCM (via ffmpeg)."""
        code, stdout, stderr = self._run_capture_text(pcm_md5_argv(path), what=what)
        digest = parse_pcm_md5(stdout) if code == 0 else None
        if digest is None:
            detail = (stderr or '').strip()[:300] or f'exit {code}'
            raise RuntimeError(f'{what} failed: {detail}')
        return digest

    def _verify_lossless_encode(self, fmt: str, wav_path: Path, out_path: Path) -> None:
        """Decode the encoded file and require the same PCM as the source WAV.

        Replaces ``flac --verify``. A hash mismatch fails the track and
        removes the output so it cannot be mistaken for a good archive
        file. If the probe itself fails (ffmpeg missing, a decode error,
        a timeout), the track still fails with a clear error but the
        output is kept. Cancel during the probe is not reported as a
        verify failure.
        """
        label = {'flac': 'FLAC', 'wavpack': 'WavPack', 'alac': 'ALAC'}.get(fmt, fmt.upper())
        what = f'ffmpeg {fmt} verify'
        try:
            expected = self._pcm_md5(wav_path, what=f'{what} (source)')
            actual = self._pcm_md5(out_path, what=what)
        except RuntimeError as exc:
            if self._cancelled:
                return
            detail = str(exc).strip() or 'probe failed'
            raise RuntimeError(f'could not verify the {label} encode: {detail}') from exc
        if self._cancelled:
            return
        if expected != actual:
            out_path.unlink(missing_ok=True)
            raise RuntimeError(
                f'{label} verify failed: the decoded {label} audio does not match the '
                f'ripped PCM (source MD5 {expected}, decoded MD5 {actual})'
            )
