# SPDX-License-Identifier: GPL-3.0-or-later
"""Album artwork download and resize.

Import concrete symbols from ``ready2rip.artwork.fetch`` (or ``image_ops`` /
``display``) to avoid package-level import cycles with metadata.
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ready2rip.artwork.display import apply_artwork_to_picture, blank_cover_texture
    from ready2rip.artwork.fetch import ArtworkFetcher
    from ready2rip.artwork.image_ops import (
        ArtworkImage,
        ArtworkSourceOptions,
        encode_jpeg_baseline,
        image_size,
    )

__all__ = [
    'ArtworkFetcher',
    'ArtworkImage',
    'ArtworkSourceOptions',
    'apply_artwork_to_picture',
    'blank_cover_texture',
    'encode_jpeg_baseline',
    'image_size',
]


def __getattr__(name: str):
    if name in {
        'ArtworkFetcher',
        'ArtworkImage',
        'ArtworkSourceOptions',
        'apply_artwork_to_picture',
        'blank_cover_texture',
        'encode_jpeg_baseline',
        'image_size',
    }:
        if name in {'encode_jpeg_baseline', 'image_size', 'ArtworkImage', 'ArtworkSourceOptions'}:
            from ready2rip.artwork import image_ops as _mod

            return getattr(_mod, name)
        if name in {'apply_artwork_to_picture', 'blank_cover_texture'}:
            from ready2rip.artwork import display as _mod

            return getattr(_mod, name)
        from ready2rip.artwork import fetch as _fetch

        return getattr(_fetch, name)
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')
