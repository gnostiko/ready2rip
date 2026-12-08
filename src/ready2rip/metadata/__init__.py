# SPDX-License-Identifier: GPL-3.0-or-later
"""Online metadata providers (MusicBrainz).

Import cache from ``ready2rip.metadata.cache`` separately to avoid cycles with
artwork packages.
"""

from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.providers import MusicBrainzProvider

__all__ = [
    'AlbumMetadata',
    'MusicBrainzProvider',
    'TrackMetadata',
]
