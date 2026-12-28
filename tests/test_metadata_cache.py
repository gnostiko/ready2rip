# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata cache prune / LRU behaviour."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ready2rip.artwork.fetch import ArtworkImage
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.cache import _CACHE_VERSION, MetadataCache
from ready2rip.metadata.models import AlbumMetadata
from ready2rip.util import MAX_DOWNLOAD_BYTES


def _disc(freedb: str) -> DiscInfo:
    return DiscInfo(
        device='/dev/sr0',
        freedb_id=freedb,
        tracks=[TrackInfo(number=1, length_sectors=1000, start_sector=0)],
    )


def _art(payload: bytes, name: str = 'local') -> ArtworkImage:
    # Minimal valid JPEG SOI/EOI so mime helpers stay happy if touched.
    data = payload if payload else b'\xff\xd8\xff\xd9'
    return ArtworkImage(
        data=data,
        mime='image/jpeg',
        width=10,
        height=10,
        source=name,
    )


def test_artwork_limit_is_100_mb() -> None:
    assert MAX_DOWNLOAD_BYTES == 100 * 1024 * 1024


def _wait_for_prune(cache: MetadataCache, timeout: float = 2.0) -> None:
    thread = cache._prune_thread
    if thread is not None:
        thread.join(timeout)
        assert not thread.is_alive()


def test_prune_on_init_false_defers_limit_enforcement(tmp_path: Path) -> None:
    seed = MetadataCache(tmp_path, max_bytes=50_000_000, prune_on_init=False)
    blob = 8000
    seed.save(
        _disc('skip1111'),
        AlbumMetadata(title='Old'),
        artwork=_art(b'\xff\xd8' + b'o' * blob + b'\xff\xd9'),
    )
    seed.save(
        _disc('skip2222'),
        AlbumMetadata(title='New'),
        artwork=_art(b'\xff\xd8' + b'n' * blob + b'\xff\xd9'),
    )
    _wait_for_prune(seed)
    for path in tmp_path.glob('*.json'):
        payload = json.loads(path.read_text(encoding='utf-8'))
        if payload.get('album', {}).get('title') == 'Old':
            payload['saved_at'] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
            path.write_text(json.dumps(payload), encoding='utf-8')

    deferred = MetadataCache(tmp_path, max_bytes=blob + 1500, prune_on_init=False)
    titles = [
        json.loads(path.read_text(encoding='utf-8'))['album']['title']
        for path in tmp_path.glob('*.json')
    ]
    assert set(titles) == {'Old', 'New'}

    deferred.prune_async()
    _wait_for_prune(deferred)
    titles = [
        json.loads(path.read_text(encoding='utf-8'))['album']['title']
        for path in tmp_path.glob('*.json')
    ]
    assert 'New' in titles
    assert 'Old' not in titles

    eager = MetadataCache(tmp_path, max_bytes=blob + 1500, prune_on_init=True)
    titles = [
        json.loads(path.read_text(encoding='utf-8'))['album']['title']
        for path in tmp_path.glob('*.json')
    ]
    assert titles == ['New']
    assert eager.max_bytes == blob + 1500


def test_prune_noop_under_budget(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, max_bytes=10_000_000, prune_on_init=False)
    cache.save(
        _disc('aaaa1111'),
        AlbumMetadata(title='A', artist='X'),
        artwork=_art(b'\xff\xd8' + b'a' * 100 + b'\xff\xd9'),
    )
    assert cache.prune() == 0
    assert list(tmp_path.glob('*.json'))


def test_prune_drops_oldest_when_over_budget(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, max_bytes=50_000_000, prune_on_init=False)
    old = _disc('bbbb2222')
    new = _disc('cccc3333')
    blob = 8000
    cache.save(
        old, AlbumMetadata(title='Old'), artwork=_art(b'\xff\xd8' + b'o' * blob + b'\xff\xd9')
    )
    cache.save(
        new, AlbumMetadata(title='New'), artwork=_art(b'\xff\xd8' + b'n' * blob + b'\xff\xd9')
    )

    # Force Old to be older in saved_at.
    for path in tmp_path.glob('*.json'):
        payload = json.loads(path.read_text(encoding='utf-8'))
        if payload.get('album', {}).get('title') == 'Old':
            payload['saved_at'] = (datetime.now(UTC) - timedelta(days=2)).isoformat()
            path.write_text(json.dumps(payload), encoding='utf-8')

    cache.max_bytes = blob + 1500  # fits one entry (~8.7 KiB), not two
    removed = cache.prune()
    assert removed >= 1
    titles = []
    for path in tmp_path.glob('*.json'):
        titles.append(json.loads(path.read_text(encoding='utf-8'))['album']['title'])
    assert 'New' in titles
    assert 'Old' not in titles


def test_prune_prefers_aged_entries_when_over_budget(tmp_path: Path) -> None:
    cache = MetadataCache(
        tmp_path,
        max_bytes=50_000_000,
        max_age=timedelta(days=90),
        prune_on_init=False,
    )
    blob = 8000
    aged = _disc('dddd4444')
    recent_small = _disc('eeee5555')
    cache.save(
        aged,
        AlbumMetadata(title='Aged'),
        artwork=_art(b'\xff\xd8' + b'a' * blob + b'\xff\xd9'),
    )
    cache.save(
        recent_small,
        AlbumMetadata(title='Recent'),
        artwork=_art(b'\xff\xd8' + b'r' * blob + b'\xff\xd9'),
    )
    for path in tmp_path.glob('*.json'):
        payload = json.loads(path.read_text(encoding='utf-8'))
        if payload.get('album', {}).get('title') == 'Aged':
            payload['saved_at'] = (datetime.now(UTC) - timedelta(days=120)).isoformat()
            path.write_text(json.dumps(payload), encoding='utf-8')
        else:
            payload['saved_at'] = datetime.now(UTC).isoformat()
            path.write_text(json.dumps(payload), encoding='utf-8')

    cache.max_bytes = blob + 1500  # fits one entry (~8.7 KiB), not two
    removed = cache.prune()
    assert removed >= 1
    titles = [
        json.loads(p.read_text(encoding='utf-8'))['album']['title'] for p in tmp_path.glob('*.json')
    ]
    assert 'Recent' in titles
    assert 'Aged' not in titles


def test_age_alone_does_not_prune_under_budget(tmp_path: Path) -> None:
    cache = MetadataCache(
        tmp_path,
        max_bytes=10_000_000,
        max_age=timedelta(days=90),
        prune_on_init=False,
    )
    cache.save(
        _disc('ffff6666'),
        AlbumMetadata(title='Ancient'),
        artwork=_art(b'\xff\xd8' + b'x' * 50 + b'\xff\xd9'),
    )
    path = next(tmp_path.glob('*.json'))
    payload = json.loads(path.read_text(encoding='utf-8'))
    payload['saved_at'] = (datetime.now(UTC) - timedelta(days=400)).isoformat()
    path.write_text(json.dumps(payload), encoding='utf-8')

    assert cache.prune() == 0
    assert path.is_file()


def test_load_touches_saved_at_for_lru(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('gggg7777')
    cache.save(info, AlbumMetadata(title='Touch Me'))
    path = next(tmp_path.glob('*.json'))
    payload = json.loads(path.read_text(encoding='utf-8'))
    payload['saved_at'] = (datetime.now(UTC) - timedelta(days=30)).isoformat()
    path.write_text(json.dumps(payload), encoding='utf-8')

    loaded = cache.load(info)
    album = loaded.album
    assert album is not None
    refreshed = json.loads(path.read_text(encoding='utf-8'))['saved_at']
    age = datetime.now(UTC) - datetime.fromisoformat(refreshed.replace('Z', '+00:00'))
    assert age < timedelta(minutes=1)


def test_prune_removes_orphan_covers(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, max_bytes=10_000_000, prune_on_init=False)
    orphan = tmp_path / 'covers' / 'orphan.jpg'
    orphan.write_bytes(b'\xff\xd8\xff\xd9')
    assert cache.prune() == 0
    assert not orphan.exists()


def test_cache_budget_is_500_mb() -> None:
    from ready2rip.metadata.cache import CACHE_MAX_BYTES

    assert CACHE_MAX_BYTES == 500 * 1024 * 1024


def test_accuraterip_round_trip(tmp_path: Path) -> None:
    from ready2rip.accuraterip import AccurateRipConfidence, AccurateRipResult

    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('iiii9999')
    results = [
        AccurateRipResult(
            track_number=1,
            confidence=AccurateRipConfidence.MATCH,
            confidence_count=12,
            message='AccurateRip v2 match',
        ),
        AccurateRipResult(
            track_number=2,
            confidence=AccurateRipConfidence.MISMATCH,
            message='no match',
        ),
    ]
    cache.save(
        info,
        AlbumMetadata(title='Verified'),
        accuraterip=results,
        accuraterip_offset=6,
    )
    loaded = cache.load(info)
    assert loaded.album is not None
    assert loaded.accuraterip_offset == 6
    assert len(loaded.accuraterip) == 2
    assert loaded.accuraterip[0].confidence == AccurateRipConfidence.MATCH
    assert loaded.accuraterip[1].confidence == AccurateRipConfidence.MISMATCH

    # Metadata-only save preserves AR.
    cache.save(info, AlbumMetadata(title='Verified edit'))
    loaded2 = cache.load(info)
    assert loaded2.album is not None
    assert loaded2.album.title == 'Verified edit'
    assert len(loaded2.accuraterip) == 2
    assert loaded2.accuraterip_offset == 6


def test_metadata_only_save_preserves_artwork(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('jjjj0000')
    blob = b'\xff\xd8' + b'c' * 80 + b'\xff\xd9'
    cache.save(info, AlbumMetadata(title='Covered'), artwork=_art(blob, name='cover'))
    loaded = cache.load(info)
    assert loaded.artwork is not None
    assert loaded.artwork.data == blob

    cache.save(info, AlbumMetadata(title='Covered edit'))
    loaded2 = cache.load(info)
    assert loaded2.album is not None
    assert loaded2.album.title == 'Covered edit'
    assert loaded2.artwork is not None
    assert loaded2.artwork.data == blob
    assert loaded2.artwork.source == 'cover'


def test_explicit_none_artwork_clears_cover(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('kkkk1111')
    cache.save(
        info,
        AlbumMetadata(title='Has art'),
        artwork=_art(b'\xff\xd8' + b'y' * 40 + b'\xff\xd9'),
    )
    assert cache.load(info).artwork is not None

    cache.save(info, AlbumMetadata(title='Cleared'), artwork=None)
    loaded = cache.load(info)
    assert loaded.album is not None
    assert loaded.album.title == 'Cleared'
    assert loaded.artwork is None
    assert not list((tmp_path / 'covers').iterdir())


def _write_entry(cache_dir: Path, cache: MetadataCache, info: DiscInfo, version) -> Path:
    """Save an entry, then rewrite its version (an older app wrote it)."""
    cache.save(info, AlbumMetadata(title='Old Album', artist='Old Artist'))
    path = next(cache_dir.glob('*.json'))
    payload = json.loads(path.read_text(encoding='utf-8'))
    payload['version'] = version
    path.write_text(json.dumps(payload), encoding='utf-8')
    return path


def test_entries_saved_before_the_new_tags_are_not_used(tmp_path: Path) -> None:
    assert _CACHE_VERSION >= 2
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('old00001')
    _write_entry(tmp_path, cache, info, 1)
    loaded = cache.load(info)
    assert loaded.album is None and loaded.artwork is None and not loaded.accuraterip


def test_an_unreadable_version_is_a_cache_miss_not_a_crash(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('old00002')
    for version in (None, 'two', [2], 0, 99):
        _write_entry(tmp_path, cache, info, version)
        assert cache.load(info).album is None, version
    path = next(tmp_path.glob('*.json'))
    path.write_text('[1, 2]', encoding='utf-8')
    assert cache.load(info).album is None


def test_an_old_entry_is_replaced_by_the_next_save(tmp_path: Path) -> None:
    cache = MetadataCache(tmp_path, prune_on_init=False)
    info = _disc('old00003')
    path = _write_entry(tmp_path, cache, info, 1)
    cache.save(info, AlbumMetadata(title='Fresh', artist='New Artist', artist_sort='New, A'))
    assert json.loads(path.read_text(encoding='utf-8'))['version'] == _CACHE_VERSION
    loaded = cache.load(info)
    assert loaded.album is not None
    assert (loaded.album.title, loaded.album.artist_sort) == ('Fresh', 'New, A')
