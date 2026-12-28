# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent per-disc metadata cache (survives app restarts)."""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ready2rip.accuraterip import (
    AccurateRipConfidence,
    AccurateRipResult,
)
from ready2rip.artwork.fetch import ArtworkImage, image_size
from ready2rip.disc.discid_util import DiscIdentifiers
from ready2rip.disc.probe import DiscInfo
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.paths import atomic_write_text
from ready2rip.util import ensure_path_under

log = logging.getLogger(__name__)

# Version 2: albums saved before the sort names, original date and media were
# kept lack those fields, so older entries are looked up again.
_CACHE_VERSION = 2
_SAFE_KEY = re.compile(r'[^A-Za-z0-9._-]+')

# Total on-disk budget for metadata JSON + covers under the cache root.
CACHE_MAX_BYTES = 500 * 1024 * 1024
# When over budget, prefer dropping entries older than this before other LRU.
CACHE_MAX_AGE = timedelta(days=90)

# Default for MetadataCache.save(artwork=…): keep prior cover files + JSON fields.
_ARTWORK_UNSET = object()


def cache_root() -> Path:
    base = os.environ.get('XDG_CACHE_HOME')
    if base:
        root = Path(base) / 'ready2rip' / 'metadata'
    else:
        root = Path.home() / '.cache' / 'ready2rip' / 'metadata'
    root.mkdir(parents=True, exist_ok=True)
    (root / 'covers').mkdir(parents=True, exist_ok=True)
    return root


def disc_cache_key(
    info: DiscInfo,
    ids: DiscIdentifiers | None = None,
) -> str:
    """Stable key for a physical disc (prefer MusicBrainz DiscID)."""
    if ids and ids.musicbrainz_discid:
        return f'mb-{ids.musicbrainz_discid}'
    if ids and ids.freedb_id:
        return f'cddb-{ids.freedb_id}'
    if info.freedb_id:
        return f'cddb-{info.freedb_id}'
    # TOC fingerprint from starts + lengths
    parts = [f'{t.number}:{t.start_sector}:{t.length_sectors}' for t in info.tracks]
    raw = '|'.join(parts)
    return 'toc-' + _SAFE_KEY.sub('_', raw)[:120]


def _safe_filename(key: str) -> str:
    return _SAFE_KEY.sub('_', key)[:180] or 'unknown'


def _album_to_dict(album: AlbumMetadata) -> dict:
    data = asdict(album)
    return data


def _album_from_dict(data: dict) -> AlbumMetadata:
    known = {f.name for f in fields(AlbumMetadata)}
    tracks_raw = data.get('tracks') or []
    tracks: list[TrackMetadata] = []
    t_known = {f.name for f in fields(TrackMetadata)}
    for t in tracks_raw:
        if not isinstance(t, dict):
            continue
        tracks.append(TrackMetadata(**{k: v for k, v in t.items() if k in t_known}))
    clean = {k: v for k, v in data.items() if k in known and k != 'tracks'}
    return AlbumMetadata(tracks=tracks, **clean)


def _parse_saved_at(raw: object, fallback: float) -> datetime:
    if isinstance(raw, str) and raw.strip():
        try:
            text = raw.strip().replace('Z', '+00:00')
            dt = datetime.fromisoformat(text)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=UTC)
            return dt.astimezone(UTC)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback, tz=UTC)


@dataclass
class _CacheEntry:
    json_path: Path
    cover_paths: list[Path]
    saved_at: datetime
    size: int


@dataclass
class MetadataCacheLoad:
    """Result of :meth:`MetadataCache.load`."""

    album: AlbumMetadata | None = None
    artwork: ArtworkImage | None = None
    accuraterip: list[AccurateRipResult] = field(default_factory=list)
    accuraterip_offset: int | None = None


def _prior_artwork_meta(prior: dict, root: Path) -> dict:
    """Return prior ``artwork_*`` fields when the cover file still exists."""
    cover_rel = prior.get('artwork_file')
    if not isinstance(cover_rel, str) or not cover_rel or Path(cover_rel).is_absolute():
        return {}
    try:
        cover_path = ensure_path_under(root, root / cover_rel)
    except ValueError:
        return {}
    if cover_path is None or not cover_path.is_file():
        return {}
    meta = {'artwork_file': cover_rel}
    for key in ('artwork_mime', 'artwork_width', 'artwork_height', 'artwork_source'):
        if key in prior:
            meta[key] = prior[key]
    return meta


def _crc_verified_from_cache(raw: object) -> bool | None:
    """Accept JSON true/false; anything else (missing, null) means not tested."""
    if raw is True or raw is False:
        return raw
    return None


def accuraterip_to_dicts(results: list[AccurateRipResult]) -> list[dict]:
    out: list[dict] = []
    for r in results:
        if r.local:
            # Mid-rip local OK/fail icons are not AccurateRip — never persist.
            continue
        out.append(
            {
                'track_number': int(r.track_number),
                'confidence': r.confidence.name,
                'confidence_count': int(r.confidence_count),
                'crc_v1': r.crc_v1 or '',
                'crc_v2': r.crc_v2 or '',
                'matched_version': r.matched_version or '',
                'message': r.message or '',
                'crc_verified': r.crc_verified,
            }
        )
    return out


def accuraterip_from_dicts(raw: object) -> list[AccurateRipResult]:
    if not isinstance(raw, list):
        return []
    out: list[AccurateRipResult] = []
    names = {c.name: c for c in AccurateRipConfidence}
    for item in raw:
        if not isinstance(item, dict):
            continue
        try:
            track_number = int(item.get('track_number') or 0)
        except (TypeError, ValueError):
            continue
        if track_number < 1:
            continue
        conf_name = str(item.get('confidence') or '').upper()
        confidence = names.get(conf_name, AccurateRipConfidence.ERROR)
        try:
            conf_count = int(item.get('confidence_count') or 0)
        except (TypeError, ValueError):
            conf_count = 0
        out.append(
            AccurateRipResult(
                track_number=track_number,
                confidence=confidence,
                confidence_count=conf_count,
                crc_v1=str(item.get('crc_v1') or ''),
                crc_v2=str(item.get('crc_v2') or ''),
                matched_version=str(item.get('matched_version') or ''),
                message=str(item.get('message') or ''),
                crc_verified=_crc_verified_from_cache(item.get('crc_verified')),
            )
        )
    return out


class MetadataCache:
    """Read/write album metadata (+ optional cover) keyed by disc identity."""

    def __init__(
        self,
        root: Path | None = None,
        *,
        max_bytes: int = CACHE_MAX_BYTES,
        max_age: timedelta = CACHE_MAX_AGE,
        prune_on_init: bool = True,
    ) -> None:
        self.root = root or cache_root()
        self.max_bytes = max(0, int(max_bytes))
        self.max_age = max_age
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / 'covers').mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._prune_thread: threading.Thread | None = None
        self._prune_pending = False
        if prune_on_init:
            self.prune()

    def _json_path(self, key: str) -> Path:
        return self.root / f'{_safe_filename(key)}.json'

    def _cover_path(self, key: str, mime: str = 'image/jpeg') -> Path:
        ext = {
            'image/png': '.png',
            'image/webp': '.webp',
            'image/gif': '.gif',
            'image/jpeg': '.jpg',
        }.get(mime, '.jpg')
        return self.root / 'covers' / f'{_safe_filename(key)}{ext}'

    def load(
        self,
        info: DiscInfo,
        ids: DiscIdentifiers | None = None,
    ) -> MetadataCacheLoad:
        with self._lock:
            return self._load_unlocked(info, ids)

    def _load_unlocked(
        self,
        info: DiscInfo,
        ids: DiscIdentifiers | None = None,
    ) -> MetadataCacheLoad:
        key = disc_cache_key(info, ids)
        path = self._json_path(key)
        if not path.is_file():
            return MetadataCacheLoad()
        try:
            payload = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as exc:
            log.warning('Failed to read metadata cache %s: %s', path, exc)
            return MetadataCacheLoad()

        if not isinstance(payload, dict) or payload.get('version') != _CACHE_VERSION:
            log.info('Ignoring outdated metadata cache %s', path)
            return MetadataCacheLoad()

        album_data = payload.get('album')
        if not isinstance(album_data, dict):
            return MetadataCacheLoad()
        try:
            album = _album_from_dict(album_data)
        except TypeError as exc:
            log.warning('Invalid album cache entry: %s', exc)
            return MetadataCacheLoad()

        art: ArtworkImage | None = None
        cover_rel = payload.get('artwork_file')
        if cover_rel and isinstance(cover_rel, str) and not Path(cover_rel).is_absolute():
            try:
                cover_path = ensure_path_under(self.root, self.root / cover_rel)
            except ValueError:
                log.warning('Ignoring cache artwork path outside cache root: %s', cover_rel)
                cover_path = None
            if cover_path is not None and cover_path.is_file():
                try:
                    data = cover_path.read_bytes()
                    mime = payload.get('artwork_mime') or 'image/jpeg'
                    width = int(payload.get('artwork_width') or 0)
                    height = int(payload.get('artwork_height') or 0)
                    if width <= 0 or height <= 0:
                        width, height = image_size(data)
                    if width > 0 and height > 0:
                        art = ArtworkImage(
                            data=data,
                            mime=mime,
                            width=width,
                            height=height,
                            source=payload.get('artwork_source') or 'cache',
                            url=str(cover_path),
                        )
                except OSError as exc:
                    log.warning('Failed to load cached cover %s: %s', cover_path, exc)

        ar_results = accuraterip_from_dicts(payload.get('accuraterip'))
        ar_offset: int | None = None
        if 'accuraterip_offset' in payload:
            try:
                ar_offset = int(payload['accuraterip_offset'])
            except (TypeError, ValueError):
                ar_offset = None

        # Touch for LRU so re-used discs survive size pruning.
        self._touch_saved_at(path, payload)
        log.info('Loaded metadata cache for %s', key)
        return MetadataCacheLoad(
            album=album,
            artwork=art,
            accuraterip=ar_results,
            accuraterip_offset=ar_offset,
        )

    def save(
        self,
        info: DiscInfo,
        album: AlbumMetadata,
        ids: DiscIdentifiers | None = None,
        artwork: ArtworkImage | object | None = _ARTWORK_UNSET,
        *,
        accuraterip: list[AccurateRipResult] | None = None,
        accuraterip_offset: int | None = None,
    ) -> None:
        """Persist album metadata (and optionally cover / AccurateRip).

        *artwork*:
        - omit / default: keep prior cover files and ``artwork_*`` JSON fields
        - ``None``: delete covers and drop ``artwork_*`` (intentional clear)
        - ``ArtworkImage``: replace cover files and metadata
        """
        with self._lock:
            self._save_unlocked(
                info,
                album,
                ids,
                artwork,
                accuraterip=accuraterip,
                accuraterip_offset=accuraterip_offset,
            )

    def _save_unlocked(
        self,
        info: DiscInfo,
        album: AlbumMetadata,
        ids: DiscIdentifiers | None = None,
        artwork: ArtworkImage | object | None = _ARTWORK_UNSET,
        *,
        accuraterip: list[AccurateRipResult] | None = None,
        accuraterip_offset: int | None = None,
    ) -> None:
        key = disc_cache_key(info, ids)
        path = self._json_path(key)
        # Preserve prior AR when this save does not refresh verify results.
        prior: dict = {}
        if path.is_file():
            try:
                prior = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                prior = {}

        art_meta: dict = {}
        if artwork is _ARTWORK_UNSET:
            # Metadata-only update: leave cover bytes on disk and re-attach JSON.
            art_meta = _prior_artwork_meta(prior, self.root)
        else:
            # Clear or replace: drop prior cover variants for this key.
            for old in (self.root / 'covers').glob(f'{_safe_filename(key)}.*'):
                try:
                    old.unlink()
                except OSError:
                    pass
            if isinstance(artwork, ArtworkImage) and artwork.data:
                cover_path = self._cover_path(key, artwork.mime)
                try:
                    cover_path.write_bytes(artwork.data)
                    art_meta = {
                        'artwork_file': str(cover_path.relative_to(self.root)),
                        'artwork_mime': artwork.mime,
                        'artwork_width': artwork.width,
                        'artwork_height': artwork.height,
                        'artwork_source': artwork.source,
                    }
                except OSError as exc:
                    log.warning('Failed to cache cover art: %s', exc)
            # artwork is None → cleared; art_meta stays empty.

        payload = {
            'version': _CACHE_VERSION,
            'key': key,
            'saved_at': datetime.now(UTC).isoformat(),
            'device': info.device,
            'track_count': info.track_count,
            'album': _album_to_dict(album),
            **art_meta,
        }
        if accuraterip is not None:
            if accuraterip:
                payload['accuraterip'] = accuraterip_to_dicts(accuraterip)
                if accuraterip_offset is not None:
                    payload['accuraterip_offset'] = int(accuraterip_offset)
            # Explicit empty list clears stale verify icons from cache.
        else:
            if isinstance(prior.get('accuraterip'), list) and prior['accuraterip']:
                payload['accuraterip'] = prior['accuraterip']
                if 'accuraterip_offset' in prior:
                    payload['accuraterip_offset'] = prior['accuraterip_offset']

        try:
            atomic_write_text(
                path,
                json.dumps(payload, indent=2, ensure_ascii=False) + '\n',
            )
            log.debug('Saved metadata cache %s', path)
        except OSError as exc:
            log.warning('Failed to write metadata cache %s: %s', path, exc)

    def prune_async(self) -> None:
        """Prune on a daemon thread, coalescing overlapping requests."""
        with self._lock:
            thread = self._prune_thread
            if thread is not None and thread.is_alive():
                self._prune_pending = True
                return
            self._prune_pending = False
            thread = threading.Thread(
                target=self._prune_worker,
                name='ready2rip-cache-prune',
                daemon=True,
            )
            self._prune_thread = thread
        thread.start()

    def _prune_worker(self) -> None:
        try:
            self.prune()
        finally:
            restart = False
            with self._lock:
                restart = self._prune_pending
                self._prune_pending = False
                self._prune_thread = None
            if restart:
                self.prune_async()

    def prune(self) -> int:
        """Delete oldest cache entries until under the size budget.

        Under budget: do nothing (no age-only expiry).
        Over budget: drop entries older than ``max_age`` first (oldest first),
        then remaining oldest by ``saved_at`` until within ``max_bytes``.
        Orphan cover files (no JSON) are removed whenever prune runs.
        Returns the number of disc entries removed.
        """
        with self._lock:
            return self._prune_unlocked()

    def _prune_unlocked(self) -> int:
        covers_dir = self.root / 'covers'
        covers_dir.mkdir(parents=True, exist_ok=True)

        entries = self._list_entries()
        referenced = {p.resolve() for e in entries for p in e.cover_paths}
        orphans_removed = 0
        for cover in covers_dir.iterdir():
            if not cover.is_file():
                continue
            try:
                if cover.resolve() not in referenced:
                    cover.unlink()
                    orphans_removed += 1
            except OSError:
                pass
        if orphans_removed:
            log.info('Removed %s orphan cover(s) from metadata cache', orphans_removed)

        total = sum(e.size for e in entries)
        if not self._size_over_budget(total):
            return 0

        now = datetime.now(UTC)
        aged = [e for e in entries if now - e.saved_at > self.max_age]
        aged.sort(key=lambda e: e.saved_at)
        recent = [e for e in entries if now - e.saved_at <= self.max_age]
        recent.sort(key=lambda e: e.saved_at)
        victims = aged + recent

        removed = 0
        for entry in victims:
            if total <= self.max_bytes:
                break
            freed = self._delete_entry(entry)
            total -= freed
            removed += 1
        if removed:
            log.info(
                'Pruned %s metadata cache entries (budget %s bytes)',
                removed,
                self.max_bytes,
            )
        return removed

    def _size_over_budget(self, total: int) -> bool:
        return self.max_bytes > 0 and total > self.max_bytes

    def has_useful_metadata(self, album: AlbumMetadata | None) -> bool:
        if album is None:
            return False
        if album.title or album.artist:
            return True
        return any(t.title or t.artist for t in album.tracks)

    def _touch_saved_at(self, path: Path, payload: dict) -> None:
        payload['saved_at'] = datetime.now(UTC).isoformat()
        try:
            atomic_write_text(
                path,
                json.dumps(payload, indent=2, ensure_ascii=False) + '\n',
            )
        except OSError as exc:
            log.debug('Could not touch cache LRU timestamp %s: %s', path, exc)

    def _list_entries(self) -> list[_CacheEntry]:
        entries: list[_CacheEntry] = []
        for path in sorted(self.root.glob('*.json')):
            if not path.is_file():
                continue
            try:
                payload = json.loads(path.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                # Unreadable JSON still counts toward size; delete as a unit.
                size = path.stat().st_size if path.is_file() else 0
                entries.append(
                    _CacheEntry(
                        json_path=path,
                        cover_paths=[],
                        saved_at=datetime.fromtimestamp(path.stat().st_mtime, tz=UTC)
                        if path.is_file()
                        else datetime.now(UTC),
                        size=size,
                    )
                )
                continue

            try:
                mtime = path.stat().st_mtime
                size = path.stat().st_size
            except OSError:
                continue
            saved_at = _parse_saved_at(payload.get('saved_at'), mtime)
            covers: list[Path] = []
            cover_rel = payload.get('artwork_file')
            if isinstance(cover_rel, str) and cover_rel and not Path(cover_rel).is_absolute():
                try:
                    cover_path = ensure_path_under(self.root, self.root / cover_rel)
                except ValueError:
                    cover_path = None
                if cover_path is not None and cover_path.is_file():
                    covers.append(cover_path)
                    try:
                        size += cover_path.stat().st_size
                    except OSError:
                        pass
            # Also count any leftover cover variants for this stem.
            stem = path.stem
            for extra in (self.root / 'covers').glob(f'{stem}.*'):
                if extra in covers:
                    continue
                if extra.is_file():
                    covers.append(extra)
                    try:
                        size += extra.stat().st_size
                    except OSError:
                        pass
            entries.append(
                _CacheEntry(
                    json_path=path,
                    cover_paths=covers,
                    saved_at=saved_at,
                    size=size,
                )
            )
        return entries

    def _delete_entry(self, entry: _CacheEntry) -> int:
        freed = 0
        for path in [entry.json_path, *entry.cover_paths]:
            try:
                if path.is_file():
                    freed += path.stat().st_size
                    path.unlink()
            except OSError as exc:
                log.debug('Failed to delete cache file %s: %s', path, exc)
        return freed
