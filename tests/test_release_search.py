# SPDX-License-Identifier: GPL-3.0-or-later
"""Find Release: query parsing, MusicBrainz parsing, matching and ranking.

All network access is mocked: the provider's ``_get_json`` is replaced by a
table of canned MusicBrainz JSON responses.
"""

from __future__ import annotations

import threading
import urllib.parse

import pytest

from ready2rip.disc.discid_util import DiscIdentifiers
from ready2rip.disc.probe import DiscInfo, TrackInfo
from ready2rip.metadata.models import AlbumMetadata, TrackMetadata
from ready2rip.metadata.providers import LookupCancelled, MusicBrainzProvider
from ready2rip.metadata.release_search import (
    MatchLevel,
    QueryKind,
    ReleaseCandidate,
    ReleaseSearchClient,
    SearchError,
    best_candidates,
    build_search_query,
    candidate_from_release_json,
    disc_match_pool,
    disc_track_lengths_s,
    friendly_error,
    is_offline_error,
    match_badge,
    parse_cdstub,
    parse_query,
    parse_release_list,
    prefill_text,
    rank_candidates,
    submission_url,
    toc_string,
)

MBID = '0a8e97fd-457c-30bc-938a-2fba79cb04e7'
MBID2 = '11111111-2222-3333-4444-555555555555'
RGID = 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'
DISCID = 'I5l9cCSFccLKFEKS.7wqSZAorPU-'


def _ids(n: int = 3) -> DiscIdentifiers:
    starts = [150 + i * 15000 for i in range(n)]
    return DiscIdentifiers(
        musicbrainz_discid=DISCID,
        last_track=n,
        offsets=(150 + n * 15000, *starts),
    )


def _disc(n: int = 3) -> DiscInfo:
    return DiscInfo('/dev/sr0', [TrackInfo(i + 1, 15000, i * 15000) for i in range(n)])


def _release(
    rid: str,
    *,
    title='Fortitude',
    tracks=3,
    fmt='CD',
    country='US',
    score=100,
    status='Official',
    discs=(),
    lengths=None,
) -> dict:
    lengths = lengths or [200000] * tracks
    return {
        'id': rid,
        'score': score,
        'title': title,
        'status': status,
        'date': '2021-04-30',
        'country': country,
        'barcode': '4050538652144',
        'artist-credit': [{'name': 'Gojira', 'artist': {'name': 'Gojira'}}],
        'label-info': [{'catalog-number': 'RR4904', 'label': {'name': 'Roadrunner'}}],
        'release-group': {'id': RGID, 'primary-type': 'Album'},
        'media': [
            {
                'format': fmt,
                'position': 1,
                'track-count': tracks,
                'discs': [{'id': d} for d in discs],
                'tracks': [
                    {
                        'number': str(i + 1),
                        'position': i + 1,
                        'length': lengths[i],
                        'recording': {
                            'id': f'rec{i}',
                            'title': f'Song {i + 1}',
                            'length': lengths[i],
                        },
                    }
                    for i in range(tracks)
                ],
            }
        ],
    }


class FakeProvider(MusicBrainzProvider):
    """MusicBrainzProvider whose HTTP layer is a dict of path → JSON."""

    def __init__(self, routes: dict[str, object], **kw) -> None:
        super().__init__(**kw)
        self.routes = routes
        self.calls: list[str] = []

    def _get_json(self, url: str):
        parsed = urllib.parse.urlparse(url)
        path = parsed.path.split('/ws/2/', 1)[1]
        query = dict(urllib.parse.parse_qsl(parsed.query))
        self.calls.append(url)
        for key, value in self.routes.items():
            route_path, _, cond = key.partition('|')
            if route_path != path:
                continue
            if cond:
                k, _, v = cond.partition('=')
                if query.get(k) != v:
                    continue
            if isinstance(value, str):
                self.last_error = value
                return None
            self.last_error = None
            return value
        self.last_error = 'MusicBrainz: HTTP 404: Not Found'
        return None


# —— parse_query ——


@pytest.mark.parametrize(
    ('text', 'kind', 'value'),
    [
        ('', QueryKind.EMPTY, ''),
        (f'https://musicbrainz.org/release/{MBID}', QueryKind.RELEASE_ID, MBID),
        (f'musicbrainz.org/release/{MBID.upper()}/discids', QueryKind.RELEASE_ID, MBID),
        (MBID, QueryKind.RELEASE_ID, MBID),
        (f'https://musicbrainz.org/release-group/{RGID}', QueryKind.RELEASE_GROUP, RGID),
        ('4050538 652144', QueryKind.BARCODE, '4050538652144'),
        ('075678263927', QueryKind.BARCODE, '075678263927'),
        ('barcode: 0756-7826-3927', QueryKind.BARCODE, '075678263927'),
        ('cat: RR 4904-2', QueryKind.CATNO, 'RR 4904-2'),
        ('catno:WPCR-80150', QueryKind.CATNO, 'WPCR-80150'),
        ('Fortitude', QueryKind.TEXT, 'Fortitude'),
        ('1999', QueryKind.TEXT, '1999'),  # a year/title, not a barcode
    ],
)
def test_parse_query_kinds(text: str, kind: QueryKind, value: str) -> None:
    q = parse_query(text)
    assert q.kind is kind
    assert q.value == value


def test_parse_query_splits_artist_and_title() -> None:
    q = parse_query('Gojira – Fortitude')
    assert (q.artist, q.title) == ('Gojira', 'Fortitude')
    q = parse_query('AC/DC - Back in Black')
    assert (q.artist, q.title) == ('AC/DC', 'Back in Black')
    assert parse_query('Jay-Z').artist == ''  # hyphen inside a word is no separator


def test_prefill_from_album_fields() -> None:
    assert prefill_text(AlbumMetadata(title='Fortitude', artist='Gojira')) == 'Gojira – Fortitude'
    assert prefill_text(AlbumMetadata(title='Fortitude')) == 'Fortitude'
    assert prefill_text(AlbumMetadata(artist='A; B', title='X')) == 'A, B – X'
    assert prefill_text(None) == ''


# —— Lucene ——


def test_build_search_query_escapes_and_fields() -> None:
    q = build_search_query(parse_query('AC/DC – Back in Black'))
    assert 'artist:"AC\\/DC"' in q
    assert 'release:"Back in Black"^3' in q
    assert build_search_query(parse_query('075678263927')) == 'barcode:075678263927'
    assert build_search_query(parse_query('cat: RR4904')) == 'catno:"RR4904"'
    free = build_search_query(parse_query('Fortitude (Deluxe)'))
    assert 'release:(Fortitude \\(Deluxe\\))' in free and 'catno:' in free
    assert build_search_query(parse_query(MBID)) == ''


# —— Parsing ——


def test_candidate_from_search_hit() -> None:
    hit = _release(MBID, tracks=11)
    del hit['media'][0]['tracks']
    cand = candidate_from_release_json(hit)
    assert cand is not None
    assert cand.release_id == MBID and cand.artist == 'Gojira'
    assert cand.labels == ['Roadrunner'] and cand.catalog_numbers == ['RR4904']
    assert cand.medium_track_counts == [11] and cand.format_label == 'CD'
    assert cand.subtitle() == 'Gojira · 2021 · US · Roadrunner · RR4904 · CD · 11 tracks'


def test_format_label_counts_media() -> None:
    cand = ReleaseCandidate(formats=['CD', 'CD', 'DVD-Video'], medium_track_counts=[10, 9, 4])
    assert cand.format_label == '2×CD + DVD-Video'
    assert cand.track_count_label == '3 discs · 10 + 9 + 4 tracks'


def test_parse_release_list_count() -> None:
    cands, total = parse_release_list(
        {'count': 120, 'releases': [_release(MBID), {'title': 'no id'}]}
    )
    assert [c.release_id for c in cands] == [MBID]
    assert total == 120
    assert parse_release_list(None) == ([], 0)


def test_parse_cdstub() -> None:
    stub = {
        'id': DISCID,
        'title': 'Home Burn',
        'artist': 'Someone',
        'track-count': 2,
        'tracks': [
            {'title': 'One', 'length': 100000},
            {'title': 'Two', 'artist': 'Guest', 'length': 0},
        ],
    }
    cand = parse_cdstub(stub, DISCID)
    assert cand is not None and cand.is_stub and cand.album is not None
    assert [t.title for t in cand.album.tracks] == ['One', 'Two']
    assert cand.album.tracks[1].artist == 'Guest'
    assert cand.album.source == 'musicbrainz-cdstub'
    assert match_badge(cand, 2) == ('CD Stub', 'warning')
    assert parse_cdstub({'releases': [{}]}) is None


# —— Matching and ranking ——


def test_rank_prefers_disc_match_then_tracks_then_cd_and_score() -> None:
    disc_lengths = disc_track_lengths_s(_disc(3))  # 200 s each
    vinyl = candidate_from_release_json(_release('v', tracks=3, fmt='12" Vinyl', score=100))
    wrong = candidate_from_release_json(_release('w', tracks=12, score=100))
    cd = candidate_from_release_json(_release('c', tracks=3, score=90))
    toc = candidate_from_release_json(_release('t', tracks=3, score=10))
    toc.match = MatchLevel.TOC
    ranked = rank_candidates([wrong, vinyl, cd, toc], disc_track_count=3, disc_lengths=disc_lengths)
    assert [c.release_id for c in ranked] == ['t', 'c', 'v', 'w']
    assert ranked[-1].match is MatchLevel.MISMATCH
    assert match_badge(ranked[-1], 3) == ('12 ≠ 3 Tracks', 'warning')


def test_lengths_match_needs_every_track_within_tolerance() -> None:
    lengths = disc_track_lengths_s(_disc(3))
    album = AlbumMetadata(tracks=[TrackMetadata(i, length_ms=200_000 + 2000) for i in (1, 2, 3)])
    cand = ReleaseCandidate(release_id='x', medium_track_counts=[3], album=album)
    assert (
        rank_candidates([cand], disc_track_count=3, disc_lengths=lengths)[0].match
        is MatchLevel.LENGTHS
    )
    album.tracks[1].length_ms = 230_000  # 30 s off: different edit
    cand.match = MatchLevel.UNKNOWN
    assert (
        rank_candidates([cand], disc_track_count=3, disc_lengths=lengths)[0].match
        is MatchLevel.TRACKS
    )


def test_rank_dedupes_by_release_id() -> None:
    a = candidate_from_release_json(_release(MBID))
    b = candidate_from_release_json(_release(MBID))
    assert len(rank_candidates([a, b])) == 1


# —— Disc helpers ——


def test_toc_and_submission_url() -> None:
    ids = _ids(3)
    assert toc_string(ids) == '1 3 45150 150 15150 30150'
    url = submission_url(ids)
    assert url.startswith('https://musicbrainz.org/cdtoc/attach?')
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
    assert q == {'id': DISCID, 'tracks': '3', 'toc': '1 3 45150 150 15150 30150'}
    assert submission_url(DiscIdentifiers()) == ''


# —— Client with mocked MusicBrainz ——


def test_lookup_disc_exact_and_fuzzy() -> None:
    routes = {
        f'discid/{DISCID}|cdstubs=no': {
            'releases': [
                _release(MBID, discs=[DISCID]),
                _release(MBID2, title='Fortitude (Japan)', country='JP'),
            ]
        }
    }
    client = ReleaseSearchClient(provider=FakeProvider(routes))
    cands = client.lookup_disc(_ids(3), 3)
    assert [c.match for c in cands] == [MatchLevel.DISC_ID, MatchLevel.TOC]
    assert all(c.album is not None for c in cands)
    assert cands[0].album.discid == DISCID and cands[1].album.discid == ''
    assert [t.length_ms for t in cands[0].album.tracks] == [200000] * 3
    call = client.provider.calls[0]
    assert 'toc=1+3+45150' in call and 'cdstubs=no' in call


def test_lookup_disc_falls_back_to_cd_stub() -> None:
    routes = {
        f'discid/{DISCID}|cdstubs=no': {'releases': []},
        f'discid/{DISCID}': {
            'id': DISCID,
            'title': 'Stub',
            'artist': 'X',
            'tracks': [{'title': 'a'}],
        },
    }
    client = ReleaseSearchClient(provider=FakeProvider(routes))
    cands = client.lookup_disc(_ids(3), 3)
    assert len(cands) == 1 and cands[0].is_stub
    assert len(client.provider.calls) == 2


def test_lookup_disc_unknown_is_empty_not_error() -> None:
    client = ReleaseSearchClient(provider=FakeProvider({}))
    assert client.lookup_disc(_ids(3), 3) == []


def test_search_text_and_errors() -> None:
    routes = {'release': {'count': 1, 'releases': [_release(MBID)]}}
    client = ReleaseSearchClient(provider=FakeProvider(routes))
    cands, total = client.search(parse_query('Gojira – Fortitude'))
    assert total == 1 and cands[0].title == 'Fortitude'
    assert 'query=' in client.provider.calls[0] and 'limit=25' in client.provider.calls[0]

    offline = ReleaseSearchClient(
        provider=FakeProvider(
            {'release': 'MusicBrainz: [Errno -3] Temporary failure in name resolution'}
        )
    )
    with pytest.raises(SearchError) as err:
        offline.search(parse_query('Gojira'))
    assert err.value.offline

    busy = ReleaseSearchClient(
        provider=FakeProvider({'release': 'MusicBrainz: HTTP 503 (service busy)'})
    )
    with pytest.raises(SearchError) as err:
        busy.search(parse_query('Gojira'))
    assert not err.value.offline


def test_search_release_group_browses_releases() -> None:
    routes = {
        f'release|release-group={RGID}': {
            'release-count': 2,
            'releases': [_release(MBID), _release(MBID2)],
        }
    }
    client = ReleaseSearchClient(provider=FakeProvider(routes))
    cands, total = client.search(parse_query(f'https://musicbrainz.org/release-group/{RGID}'))
    assert total == 2 and len(cands) == 2


def test_load_release_accepts_legacy_rich_credits_flag() -> None:
    """Lookups still accept rich_credits= for tests; callers always request full details."""
    routes = {f'release/{MBID}': _release(MBID)}
    client = ReleaseSearchClient(
        rich_credits=False, provider=FakeProvider(routes, rich_credits=False)
    )
    album = client.load_release(MBID, disc_track_count=3)
    assert album.title == 'Fortitude' and album.musicbrainz_release_id == MBID
    assert client.provider.rich_credits is False


def test_cancel_stops_before_the_next_request() -> None:
    client = ReleaseSearchClient(provider=FakeProvider({'release': {'releases': []}}))
    client.cancel()
    with pytest.raises(LookupCancelled):
        client.search(parse_query('Gojira'))
    assert client.provider.calls == []


def test_rate_limit_wait_is_cancellable(monkeypatch) -> None:
    from ready2rip.metadata import providers

    provider = MusicBrainzProvider()
    provider.cancel_event = threading.Event()
    # Force the shared limiter to believe a request just happened far in the future
    # so _throttle() must sleep (and can be cancelled mid-wait).
    providers._MB_RATE._last = providers.time.monotonic() + 30
    threading.Timer(0.05, provider.cancel_event.set).start()
    start = providers.time.monotonic()
    with pytest.raises(LookupCancelled):
        provider._throttle()
    assert providers.time.monotonic() - start < 5


def test_offline_detection() -> None:
    assert is_offline_error('MusicBrainz: [Errno -2] Name or service not known')
    assert is_offline_error('network is unreachable')
    assert not is_offline_error('HTTP 503 (service busy)')


def test_user_agent_identifies_the_app() -> None:
    from ready2rip.metadata.providers import USER_AGENT

    assert USER_AGENT.startswith('Ready2Rip/') and 'github.com/gnostiko/ready2rip' in USER_AGENT


def test_load_tracklist_gives_lengths_for_matching() -> None:
    routes = {f'release/{MBID}': _release(MBID, lengths=[201000, 199000, 200500])}
    client = ReleaseSearchClient(provider=FakeProvider(routes))
    album = client.load_tracklist(MBID, disc_track_count=3)
    assert album is not None
    cand = candidate_from_release_json(_release(MBID))
    cand.album = album
    ranked = rank_candidates(
        [cand], disc_track_count=3, disc_lengths=disc_track_lengths_s(_disc(3))
    )
    assert ranked[0].match is MatchLevel.LENGTHS
    assert 'inc=recordings' in client.provider.calls[0]
    assert ReleaseSearchClient(provider=FakeProvider({})).load_tracklist(MBID) is None


def test_mismatch_badge_for_multi_disc_release() -> None:
    cand = ReleaseCandidate(release_id='x', medium_track_counts=[6, 5], match=MatchLevel.MISMATCH)
    assert match_badge(cand, 11) == ('Track Count Differs', 'warning')


def test_friendly_error_messages() -> None:
    assert 'busy' in friendly_error('MusicBrainz: HTTP 503 (service busy)')
    assert 'too long' in friendly_error('timed out')
    assert friendly_error('boom').endswith('(boom).')
    assert friendly_error('') == 'Something went wrong while talking to MusicBrainz.'


def _cand(match, *, stub=False, rid='x'):
    return ReleaseCandidate(
        release_id='' if stub else rid,
        title='Album',
        artist='Artist',
        match=match,
        is_stub=stub,
        album=AlbumMetadata(title='Album', artist='Artist', source='musicbrainz-cdstub')
        if stub
        else None,
    )


def _rids(ranked):
    return [c.release_id or 'stub' for c in ranked]


def test_best_candidate_exact_disc_id_beats_fuzzy_toc() -> None:
    exact = _cand(MatchLevel.DISC_ID, rid='exact')
    fuzzy = _cand(MatchLevel.TOC, rid='fuzzy')
    # Weaker TOC hits never outrank (or block) an exact match.
    assert best_candidates([fuzzy, exact])[0] is exact
    assert best_candidates([exact])[0] is exact


def test_best_candidate_picks_one_of_several_exact() -> None:
    # Several exact matches: official CD first, then the earliest date.
    def exact(rid, *, fmt='CD', status='Official', date=''):
        cand = _cand(MatchLevel.DISC_ID, rid=rid)
        cand.formats = [fmt]
        cand.status = status
        cand.date = date
        return cand

    ranked = best_candidates(
        [
            exact('vinyl', fmt='Vinyl'),
            exact('bootleg', status='Bootleg'),
            exact('late', date='2011'),
            exact('early', date='1999'),
        ]
    )
    assert _rids(ranked) == ['early', 'late', 'bootleg', 'vinyl']


def test_best_candidate_fuzzy_toc_prefers_closest_track_lengths() -> None:
    def with_lengths(rid, lengths_ms):
        cand = _cand(MatchLevel.TOC, rid=rid)
        tracks = [TrackMetadata(i + 1, length_ms=ms) for i, ms in enumerate(lengths_ms)]
        cand.album = AlbumMetadata(title='Album', artist='Artist', tracks=tracks)
        return cand

    far = with_lengths('far', [200_000, 180_000])
    near = with_lengths('near', [180_300, 200_100])
    ranked = best_candidates([far, near], disc_track_count=2, disc_lengths=[180.0, 200.0])
    assert _rids(ranked) == ['near', 'far']


def test_best_candidate_stub_last_and_empty() -> None:
    stub = _cand(MatchLevel.DISC_ID, stub=True)
    toc = _cand(MatchLevel.TOC, rid='toc')
    assert best_candidates([stub, toc])[0] is toc
    assert best_candidates([stub])[0] is stub
    assert best_candidates([]) == []
    # Duplicates collapse to one entry.
    assert len(best_candidates([toc, _cand(MatchLevel.TOC, rid='toc')])) == 1


def test_disc_match_pool_uses_the_strongest_tier_only() -> None:
    exact = _cand(MatchLevel.DISC_ID, rid='exact')
    toc = _cand(MatchLevel.TOC, rid='toc')
    stub = _cand(MatchLevel.DISC_ID, stub=True)
    # One exact match stays a single result even with weaker hits beside it.
    assert _rids(disc_match_pool([toc, exact, stub])) == ['exact']
    two = _cand(MatchLevel.DISC_ID, rid='two')
    assert set(_rids(disc_match_pool([exact, two, toc]))) == {'exact', 'two'}
    assert _rids(disc_match_pool([toc, stub])) == ['toc']
    assert _rids(disc_match_pool([stub])) == ['stub']
    assert disc_match_pool([]) == []
