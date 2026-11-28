# SPDX-License-Identifier: GPL-3.0-or-later
"""Baseline JPEG encode for embeds / folder covers."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

pytest.importorskip('PIL')
from PIL import Image

from ready2rip.artwork.fetch import (
    JPEG_EMBED_QUALITY,
    ArtworkFetcher,
    ArtworkImage,
    encode_jpeg_baseline,
    jpeg_as_baseline,
)
from ready2rip.rip.artwork_prep import prepare_artwork, scaled_embed
from ready2rip.rip.engine_types import RipJob


def _rgb_image(size: int = 64, *, color=(40, 80, 120)) -> Image.Image:
    return Image.new('RGB', (size, size), color)


def _png_noise(size: int = 900) -> bytes:
    """Large PNG so JPEG Q90 embed is clearly smaller than the folder cover."""
    import random

    rng = random.Random(42)
    im = Image.new('RGB', (size, size))
    pix = im.load()
    assert pix is not None
    for y in range(size):
        for x in range(size):
            pix[x, y] = (rng.randint(0, 255), rng.randint(0, 255), rng.randint(0, 255))
    buf = io.BytesIO()
    im.save(buf, format='PNG')
    return buf.getvalue()


def _is_baseline_jpeg(data: bytes) -> bool:
    """True when the JPEG uses SOF0 (baseline), not SOF2 (progressive)."""
    assert data[:3] == b'\xff\xd8\xff'
    i = 2
    while i < len(data) - 3:
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xC0, 0xC2):  # SOF0 baseline / SOF2 progressive
            return marker == 0xC0
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        if i + 3 >= len(data):
            break
        length = int.from_bytes(data[i + 2 : i + 4], 'big')
        i += 2 + length
    return False


def test_encode_jpeg_baseline_is_not_progressive() -> None:
    data = encode_jpeg_baseline(_rgb_image(), quality=JPEG_EMBED_QUALITY)
    assert _is_baseline_jpeg(data)
    with Image.open(io.BytesIO(data)) as im:
        assert not im.info.get('progressive')
        assert im.size == (64, 64)


def test_jpeg_as_baseline_strips_progressive() -> None:
    buf = io.BytesIO()
    _rgb_image(128).save(buf, format='JPEG', quality=85, progressive=True)
    progressive = buf.getvalue()
    assert not _is_baseline_jpeg(progressive)

    src = ArtworkImage(
        data=progressive,
        mime='image/jpeg',
        width=128,
        height=128,
        source='test',
    )
    out = jpeg_as_baseline(src)
    assert out.mime == 'image/jpeg'
    assert _is_baseline_jpeg(out.data)
    with Image.open(io.BytesIO(out.data)) as im:
        assert not im.info.get('progressive')


def test_resize_always_reencodes_baseline_q90() -> None:
    """Even when already under max_edge, resize must re-encode baseline Q90."""
    buf = io.BytesIO()
    _rgb_image(200).save(buf, format='JPEG', quality=50, progressive=True)
    src = ArtworkImage(
        data=buf.getvalue(),
        mime='image/jpeg',
        width=200,
        height=200,
        source='test',
    )
    out = ArtworkFetcher().resize(src, 600)
    assert out.width == 200
    assert out.height == 200
    assert out.mime == 'image/jpeg'
    assert _is_baseline_jpeg(out.data)
    # Quality is not stored as a readable field; size should exceed Q50 progressive.
    assert len(out.data) > len(src.data) // 2


def test_resize_png_under_max_edge_is_jpeg_q90_not_original() -> None:
    """900px PNG with 1200px lossless cap must still become JPEG Q90, not PNG."""
    png = _png_noise(900)
    src = ArtworkImage(
        data=png,
        mime='image/png',
        width=900,
        height=900,
        source='caa',
    )
    out = ArtworkFetcher().resize(src, 1200)
    assert out.mime == 'image/jpeg'
    assert out.width == 900
    assert out.height == 900
    assert _is_baseline_jpeg(out.data)
    assert out.data != png
    assert len(out.data) < len(png)


def test_scaled_embed_never_returns_source_bytes() -> None:
    png = _png_noise(64)
    src = ArtworkImage(
        data=png, mime='image/png', width=64, height=64, source='test'
    )
    out = scaled_embed(src, 1200)
    assert out is not None
    assert out.data != png
    assert out.mime == 'image/jpeg'


def test_prepare_artwork_folder_original_embeds_jpeg(tmp_path: Path) -> None:
    """Folder cover keeps original bytes; embeds are always JPEG Q90."""
    png = _png_noise(900)
    folder = ArtworkImage(
        data=png, mime='image/png', width=900, height=900, source='caa'
    )
    job = RipJob(
        device='/dev/null',
        output_directory=tmp_path,
        track_numbers=[1],
        embed_artwork=True,
        embed_artwork_lossless=True,
        artwork_max_size=600,
        artwork_max_size_lossless=1200,
        folder_artwork=folder,
        save_cover_file=True,
    )
    embeds, folder_art, cover_path, _notes = prepare_artwork(job, tmp_path)
    assert folder_art is not None
    assert folder_art.data == png
    assert cover_path == tmp_path / 'cover.png'
    assert cover_path is not None and cover_path.read_bytes() == png

    assert embeds.lossy is not None
    assert embeds.lossless is not None
    assert embeds.lossy.mime == 'image/jpeg'
    assert embeds.lossless.mime == 'image/jpeg'
    assert embeds.lossy.width == 600
    assert embeds.lossless.width == 900  # under 1200 → keep pixels, still JPEG
    assert embeds.lossless.data != png
    assert len(embeds.lossless.data) < len(png)
    assert _is_baseline_jpeg(embeds.lossy.data)
    assert _is_baseline_jpeg(embeds.lossless.data)
