# SPDX-License-Identifier: GPL-3.0-or-later
"""Parse MusicBrainz recording/work/release relations into credit fields."""

from __future__ import annotations

from collections.abc import Set
from typing import Any

from ready2rip.tags.artists import join_artists, split_artists


def _rel_type(rel: dict[str, Any]) -> str:
    return str(rel.get('type') or '').strip().casefold()


def _artist_from_rel(rel: dict[str, Any]) -> dict[str, Any] | None:
    artist = rel.get('artist')
    if isinstance(artist, dict) and (artist.get('name') or artist.get('id')):
        return artist
    return None


def _artist_name_from_rel(rel: dict[str, Any]) -> str:
    artist = _artist_from_rel(rel)
    if artist is None:
        return ''
    return str(artist.get('name') or '').strip()


def _artist_type(artist: dict[str, Any] | None) -> str:
    if not artist:
        return ''
    return str(artist.get('type') or '').strip().casefold()


def _uniq_join(names: list[str]) -> str:
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        text = (name or '').strip()
        if not text:
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(text)
    return join_artists(out)


def _collect_artist_names(
    relations: list[Any] | None,
    *,
    roles: Set[str],
) -> list[str]:
    """Ordered unique artist names for any of *roles*."""
    want = {r.casefold() for r in roles}
    out: list[str] = []
    seen: set[str] = set()
    for rel in relations or []:
        if not isinstance(rel, dict):
            continue
        if _rel_type(rel) not in want:
            continue
        target = str(rel.get('target-type') or '').casefold()
        if target and target != 'artist' and 'artist' not in rel:
            continue
        name = _artist_name_from_rel(rel)
        if not name:
            continue
        key = name.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def _collect_sort_names(
    relations: list[Any] | None,
    *,
    roles: Set[str],
    into: dict[str, str],
) -> None:
    """Remember MusicBrainz sort names (by folded artist name) for *roles*."""
    want = {r.casefold() for r in roles}
    for rel in relations or []:
        if not isinstance(rel, dict) or _rel_type(rel) not in want:
            continue
        artist = _artist_from_rel(rel)
        if artist is None:
            continue
        name = str(artist.get('name') or '').strip()
        sort = str(artist.get('sort-name') or '').strip()
        if name and sort:
            into.setdefault(name.casefold(), sort)


def _sort_names_for(names: list[str], known: dict[str, str]) -> str:
    """Sort names in the order of *names* (the name stands in for a missing one)."""
    if not any(n.casefold() in known for n in names):
        return ''
    return join_artists([known.get(n.casefold(), n) for n in names])


def _work_from_rel(rel: dict[str, Any]) -> dict[str, Any] | None:
    work = rel.get('work')
    if isinstance(work, dict) and (work.get('title') or work.get('id')):
        return work
    return None


_PERFORMANCE_TYPES = frozenset(
    {
        'performance',
        'performance of',
        'recording of',
        'partial recording of',
    }
)

_PRODUCER_TYPES = frozenset({'producer'})
_ENGINEER_TYPES = frozenset({'engineer'})
_MIXER_TYPES = frozenset({'mix', 'mixer'})
_ENSEMBLE_ARTIST_TYPES = frozenset({'group', 'choir', 'character', 'other'})
_ORCHESTRA_ARTIST_TYPES = frozenset({'orchestra'})
_INSTRUMENT_TYPES = frozenset({'instrument', 'instrumental'})
_VOCAL_TYPES = frozenset({'vocal', 'vocals'})


def _recording_works(recording: dict[str, Any]) -> list[dict[str, Any]]:
    works: list[dict[str, Any]] = []
    seen: set[str] = set()
    for rel in recording.get('relations') or []:
        if not isinstance(rel, dict):
            continue
        if _rel_type(rel) not in _PERFORMANCE_TYPES:
            continue
        work = _work_from_rel(rel)
        if work is None:
            continue
        wid = str(work.get('id') or work.get('title') or '')
        if wid in seen:
            continue
        seen.add(wid)
        works.append(work)
    return works


def _parent_works(work: dict[str, Any]) -> list[dict[str, Any]]:
    """Works this *work* is a part of (skip collection/medley-like parents)."""
    parents: list[dict[str, Any]] = []
    skip_attrs = {'collection', 'medley', 'soundtrack', 'compilation'}
    for rel in work.get('relations') or []:
        if not isinstance(rel, dict):
            continue
        if _rel_type(rel) not in {'part of', 'parts'}:
            continue
        parent = rel.get('work')
        if not isinstance(parent, dict):
            continue
        attrs = {str(a).casefold() for a in (rel.get('attributes') or []) if a is not None}
        if attrs & skip_attrs:
            continue
        ptype = str(parent.get('type') or '').casefold()
        if ptype in {'collection', 'medley'}:
            continue
        parents.append(parent)
    return parents


def _part_ordering(work: dict[str, Any], parent: dict[str, Any]) -> tuple[int, int]:
    """Best-effort (movementnumber, movementtotal) from part-of attributes."""
    number = 0
    total = 0
    for rel in work.get('relations') or []:
        if not isinstance(rel, dict):
            continue
        if _rel_type(rel) not in {'part of', 'parts'}:
            continue
        other = rel.get('work') or {}
        if str(other.get('id') or '') != str(parent.get('id') or ''):
            continue
        ordering = rel.get('ordering-key')
        if ordering is not None:
            try:
                number = int(ordering)
            except (TypeError, ValueError):
                pass
        for attr in rel.get('attributes') or []:
            text = str(attr)
            if text.isdigit():
                number = number or int(text)
        break
    siblings = 0
    for rel in parent.get('relations') or []:
        if not isinstance(rel, dict):
            continue
        if _rel_type(rel) != 'parts':
            continue
        child = rel.get('work')
        if isinstance(child, dict) and (child.get('id') or child.get('title')):
            siblings += 1
    if siblings > 0:
        total = siblings
    return number, total


def _rel_attributes(rel: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for attr in rel.get('attributes') or []:
        text = str(attr or '').strip()
        if text:
            out.append(text)
    return out


def _format_performer(name: str, instruments: list[str]) -> str:
    name = (name or '').strip()
    if not name:
        return ''
    instruments = [i.strip() for i in instruments if (i or '').strip()]
    if not instruments:
        return name
    return f'{name} ({", ".join(instruments)})'


def _collect_performers(relations: list[Any] | None) -> list[str]:
    """Build PERFORMER strings as ``Name (instrument)``."""
    out: list[str] = []
    seen: set[str] = set()
    for rel in relations or []:
        if not isinstance(rel, dict):
            continue
        rtype = _rel_type(rel)
        if rtype not in _INSTRUMENT_TYPES | _VOCAL_TYPES:
            continue
        name = _artist_name_from_rel(rel)
        if not name:
            continue
        attrs = _rel_attributes(rel)
        if rtype in _VOCAL_TYPES and not attrs:
            attrs = ['vocals']
        formatted = _format_performer(name, attrs)
        key = formatted.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(formatted)
    return out


def _collect_ensemble_orchestra(
    relations: list[Any] | None,
) -> tuple[list[str], list[str]]:
    """Split related artists into ensemble vs orchestra by MB artist type."""
    ensembles: list[str] = []
    orchestras: list[str] = []
    seen_e: set[str] = set()
    seen_o: set[str] = set()
    for rel in relations or []:
        if not isinstance(rel, dict):
            continue
        artist = _artist_from_rel(rel)
        if artist is None:
            continue
        name = str(artist.get('name') or '').strip()
        if not name:
            continue
        atype = _artist_type(artist)
        rtype = _rel_type(rel)
        # Explicit orchestra/ensemble role, or performing group types.
        if atype in _ORCHESTRA_ARTIST_TYPES or rtype == 'orchestra':
            key = name.casefold()
            if key not in seen_o:
                seen_o.add(key)
                orchestras.append(name)
            continue
        if atype in _ENSEMBLE_ARTIST_TYPES or rtype in {
            'performing orchestra',
            'ensemble',
            'choir',
        }:
            # Skip people who already appear as instrument performers.
            if rtype in _INSTRUMENT_TYPES | _VOCAL_TYPES:
                continue
            key = name.casefold()
            if key not in seen_e and key not in seen_o:
                seen_e.add(key)
                ensembles.append(name)
    return ensembles, orchestras


def credits_from_relations(
    relations: list[Any] | None,
    *,
    rich: bool = True,
) -> dict[str, Any]:
    """Parse artist-credit roles from a relations list (recording or release)."""
    empty = _empty_credits()
    if not relations:
        return empty
    composers = _collect_artist_names(relations, roles={'composer'})
    out = {
        **empty,
        'composer': _uniq_join(composers),
    }
    if not rich:
        return out

    lyricists = _collect_artist_names(relations, roles={'lyricist'})
    conductors = _collect_artist_names(relations, roles={'conductor'})
    producers = _collect_artist_names(relations, roles=_PRODUCER_TYPES)
    engineers = _collect_artist_names(relations, roles=_ENGINEER_TYPES)
    mixers = _collect_artist_names(relations, roles=_MIXER_TYPES)
    performers = _collect_performers(relations)
    ensembles, orchestras = _collect_ensemble_orchestra(relations)
    return {
        'composer': _uniq_join(composers),
        'lyricist': _uniq_join(lyricists),
        'conductor': _uniq_join(conductors),
        'work': '',
        'movement': '',
        'movementnumber': 0,
        'movementtotal': 0,
        'showmovement': False,
        'producer': _uniq_join(producers),
        'engineer': _uniq_join(engineers),
        'mixer': _uniq_join(mixers),
        'performer': _uniq_join(performers),
        'ensemble': _uniq_join(ensembles),
        'orchestra': _uniq_join(orchestras),
    }


def _empty_credits() -> dict[str, Any]:
    return {
        'composer': '',
        'composersort': '',
        'lyricist': '',
        'conductor': '',
        'work': '',
        'movement': '',
        'movementnumber': 0,
        'movementtotal': 0,
        'showmovement': False,
        'producer': '',
        'engineer': '',
        'mixer': '',
        'performer': '',
        'ensemble': '',
        'orchestra': '',
    }


def credits_from_recording(
    recording: dict[str, Any] | None,
    *,
    rich: bool = True,
) -> dict[str, Any]:
    """Return credit fields for one recording.

    When *rich* is False, only ``composer`` is filled (identity-level).
    MB work hierarchy still supplies composer/lyricist/conductor on linked works
    when rich; Work/movement come from parent/child works.
    """
    empty = _empty_credits()
    if not recording:
        return empty

    base = credits_from_relations(recording.get('relations'), rich=rich)
    composer_sorts: dict[str, str] = {}
    _collect_sort_names(recording.get('relations'), roles={'composer'}, into=composer_sorts)
    composers = split_artists(base['composer'])
    lyricists = split_artists(base['lyricist']) if rich else []
    conductors = split_artists(base['conductor']) if rich else []
    producers = split_artists(base['producer']) if rich else []
    engineers = split_artists(base['engineer']) if rich else []
    mixers = split_artists(base['mixer']) if rich else []
    performers = split_artists(base['performer']) if rich else []
    ensembles = split_artists(base['ensemble']) if rich else []
    orchestras = split_artists(base['orchestra']) if rich else []

    work_title = ''
    movement = ''
    movementnumber = 0
    movementtotal = 0
    showmovement = False

    works = _recording_works(recording)
    if works:
        primary = works[0]
        for candidate in works:
            if _parent_works(candidate):
                primary = candidate
                break
        parents = _parent_works(primary)
        if parents:
            parent = max(parents, key=lambda w: len(str(w.get('title') or '')))
            if rich:
                work_title = str(parent.get('title') or '').strip()
                movement = str(primary.get('title') or '').strip()
                movementnumber, movementtotal = _part_ordering(primary, parent)
                showmovement = bool(work_title and movement)
            credit_works = [primary, parent]
        else:
            if rich:
                work_title = str(primary.get('title') or '').strip()
            credit_works = [primary]
        for w in credit_works:
            rels = w.get('relations') or []
            composers.extend(_collect_artist_names(rels, roles={'composer'}))
            _collect_sort_names(rels, roles={'composer'}, into=composer_sorts)
            if rich:
                lyricists.extend(_collect_artist_names(rels, roles={'lyricist'}))
                conductors.extend(_collect_artist_names(rels, roles={'conductor'}))

    composer = _uniq_join(composers)
    return {
        'composer': composer,
        'composersort': _sort_names_for(split_artists(composer), composer_sorts),
        'lyricist': _uniq_join(lyricists),
        'conductor': _uniq_join(conductors),
        'work': work_title,
        'movement': movement,
        'movementnumber': int(movementnumber or 0),
        'movementtotal': int(movementtotal or 0),
        'showmovement': bool(showmovement),
        'producer': _uniq_join(producers),
        'engineer': _uniq_join(engineers),
        'mixer': _uniq_join(mixers),
        'performer': _uniq_join(performers),
        'ensemble': _uniq_join(ensembles),
        'orchestra': _uniq_join(orchestras),
    }


def credits_from_release(
    release: dict[str, Any] | None,
    *,
    rich: bool = True,
) -> dict[str, str]:
    """Album-level production / ensemble credits from release relations."""
    if not rich or not release:
        return {
            'producer': '',
            'engineer': '',
            'mixer': '',
            'ensemble': '',
            'orchestra': '',
        }
    parsed = credits_from_relations(release.get('relations'), rich=True)
    return {
        'producer': str(parsed.get('producer') or ''),
        'engineer': str(parsed.get('engineer') or ''),
        'mixer': str(parsed.get('mixer') or ''),
        'ensemble': str(parsed.get('ensemble') or ''),
        'orchestra': str(parsed.get('orchestra') or ''),
    }


def release_group_is_compilation(rg: dict[str, Any] | None) -> bool:
    if not rg:
        return False
    for item in rg.get('secondary-types') or []:
        if str(item).strip().casefold() == 'compilation':
            return True
    return False


def release_group_primary_type(rg: dict[str, Any] | None) -> str:
    if not rg:
        return ''
    return str(rg.get('primary-type') or '').strip()


def is_va_album_artist(artist: str | None) -> bool:
    """True when album artist looks like Various Artists / VA."""
    name = (artist or '').strip().casefold()
    return name in {'various artists', 'various', 'va', 'v/a'}


def merge_album_track_credits(
    track_value: str,
    album_value: str,
) -> str:
    """Prefer track credit; fall back to album-level."""
    if (track_value or '').strip():
        return track_value.strip()
    return (album_value or '').strip()
