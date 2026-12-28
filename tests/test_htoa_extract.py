# SPDX-License-Identifier: GPL-3.0-or-later
"""HTOA extract uses the same mode→paranoia flags as track extract."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from ready2rip.disc.htoa import HtoaInfo, extract_htoa
from ready2rip.rip.paranoia_stats import ParanoiaStats
from ready2rip.rip.secure import (
    burst_paranoia_flags,
    secure_paranoia_flags,
)


def _htoa(sectors: int = 150) -> HtoaInfo:
    return HtoaInfo(length_sectors=sectors)


def _htoa_bytes(sectors: int) -> int:
    return 44 + int(sectors) * 2352


def _write_htoa_wav(path: Path, sectors: int, *, size: int | None = None) -> None:
    nbytes = _htoa_bytes(sectors) if size is None else int(size)
    path.write_bytes(b'RIFF' + b'\0' * max(0, nbytes - 4))


def _capture_cmd(tmp_path: Path, *, mode: str) -> list[str]:
    wav = tmp_path / 'htoa.wav'
    _write_htoa_wav(wav, 150)
    cmds: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        cmds.append(list(cmd))
        return ParanoiaStats()

    with (
        patch('ready2rip.util.find_cdparanoia', return_value='cdparanoia'),
        patch('ready2rip.rip.paranoia_run.run_paranoia_streaming', side_effect=fake_run),
    ):
        stats = extract_htoa('/dev/sr0', _htoa(), wav, mode=mode)

    assert cmds, 'streaming paranoia runner was not called'
    assert isinstance(stats, ParanoiaStats)
    return cmds[0]


def test_htoa_secure_uses_abort_on_skip(tmp_path: Path) -> None:
    cmd = _capture_cmd(tmp_path, mode='secure')
    for flag in secure_paranoia_flags():
        assert flag in cmd
    assert '-Z' not in cmd


def test_htoa_burst_disables_paranoia_quietly(tmp_path: Path) -> None:
    cmd = _capture_cmd(tmp_path, mode='burst')
    for flag in burst_paranoia_flags():
        assert flag in cmd
    assert '-q' in cmd
    assert '-X' not in cmd


def test_htoa_overread_widens_lead_in_then_trims(tmp_path: Path) -> None:
    from ready2rip.disc.overread import OverreadCapability

    wav = tmp_path / 'htoa.wav'
    # Oversized WAV so trim_wav_to_expected has work to do after extract.
    sectors = 300
    expected = 44 + sectors * 2352
    wav.write_bytes(b'RIFF' + b'\0' * (expected + 2352))
    cmds: list[list[str]] = []
    seen: dict[str, object] = {}

    def fake_run(cmd, **kwargs):
        cmds.append(list(cmd))
        seen.update(kwargs)
        return ParanoiaStats()

    with (
        patch('ready2rip.util.find_cdparanoia', return_value='cdparanoia'),
        patch('ready2rip.rip.paranoia_run.run_paranoia_streaming', side_effect=fake_run),
    ):
        extract_htoa(
            '/dev/sr0',
            _htoa(sectors),
            wav,
            mode='secure',
            sample_offset=667,
            overread=OverreadCapability(lead_in=True, lead_out=False),
        )

    assert cmds
    span = next(a for a in cmds[0] if a.startswith('[.'))
    # Lead-in widen: start < 0 for +667 samples.
    assert span.startswith('[.-')
    assert wav.stat().st_size == expected
    assert seen.get('allow_nonzero') is True


def test_htoa_secure_rejects_aborted_pass(tmp_path: Path) -> None:
    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.run_context import RipRunContext

    engine = RipEngine()
    dest = tmp_path / 'htoa.wav'
    job = RipJob(device='/dev/sr0', track_numbers=[1], output_directory=tmp_path)
    ctx = RipRunContext(job=job, tmp_path=tmp_path)

    def fake_extract(*_args, **_kwargs):
        _write_htoa_wav(dest, 150)
        return ParanoiaStats(exit_code=0, readerrs=1, finished=True)

    with patch('ready2rip.rip.engine_extract.extract_htoa', side_effect=fake_extract):
        try:
            engine._htoa_extract_wav(ctx, _htoa(), dest, pass_mode='secure')
        except RuntimeError as exc:
            assert 'aborted' in str(exc).lower()
        else:
            raise AssertionError('aborted Secure HTOA read should be rejected')


def test_htoa_burst_rejects_truncated_wav(tmp_path: Path) -> None:
    wav = tmp_path / 'htoa.wav'
    short = _htoa_bytes(150) - 2352

    def fake_run(cmd, **_kwargs):
        _write_htoa_wav(wav, 150, size=short)
        return ParanoiaStats()

    with (
        patch('ready2rip.util.find_cdparanoia', return_value='cdparanoia'),
        patch('ready2rip.rip.paranoia_run.run_paranoia_streaming', side_effect=fake_run),
    ):
        try:
            extract_htoa('/dev/sr0', _htoa(), wav, mode='burst')
        except RuntimeError as exc:
            assert 'incomplete' in str(exc).lower()
        else:
            raise AssertionError('truncated Burst HTOA read should be rejected')


def test_htoa_recovery_accepts_ninety_percent_wav(tmp_path: Path) -> None:
    from ready2rip.rip.secure import RECOVERY_MIN_WAV_RATIO, wav_size_minimum

    wav = tmp_path / 'htoa.wav'
    expected = _htoa_bytes(150)
    kept = wav_size_minimum(expected, RECOVERY_MIN_WAV_RATIO) + 20
    assert kept < expected

    def fake_run(cmd, **_kwargs):
        _write_htoa_wav(wav, 150, size=kept)
        return ParanoiaStats()

    with (
        patch('ready2rip.util.find_cdparanoia', return_value='cdparanoia'),
        patch('ready2rip.rip.paranoia_run.run_paranoia_streaming', side_effect=fake_run),
    ):
        extract_htoa('/dev/sr0', _htoa(), wav, mode='recovery')
    assert wav.stat().st_size == kept


def test_htoa_failure_continues_when_stop_is_off(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ready2rip.rip.engine import RipEngine
    from ready2rip.rip.engine_types import RipJob
    from ready2rip.rip.job_extract import sync_job_extract_flags
    from ready2rip.rip.run_context import RipRunContext

    def _job(**overrides: object) -> RipJob:
        values: dict[str, object] = {
            'device': '/dev/sr0',
            'track_numbers': [1, 2],
            'output_directory': tmp_path,
            'rip_mode': 'archival',
            'stop_on_failed_track': False,
            'rip_htoa': True,
        }
        values.update(overrides)
        job = RipJob(**values)  # type: ignore[arg-type]
        sync_job_extract_flags(job)
        return job

    engine = RipEngine()
    ctx = RipRunContext(job=_job(), htoa_info=SimpleNamespace(message='HTOA'), tmp_path=tmp_path)
    ctx.report = lambda *_a, **_k: None
    engine._rip_htoa_unit = lambda *_a, **_k: (  # type: ignore[method-assign]
        False,
        None,
        [],
        ['Non-silent HTOA detected (0:10) — ripping', 'HTOA extract failed: mismatch'],
    )
    engine._stage_htoa(ctx)
    assert any('HTOA extract failed' in note for note in ctx.notes)
    assert ctx.htoa_done is False

    stopped = RipEngine()
    stop_ctx = RipRunContext(
        job=_job(stop_on_failed_track=True),
        htoa_info=SimpleNamespace(message='HTOA'),
        tmp_path=tmp_path,
    )
    stop_ctx.report = lambda *_a, **_k: None
    stopped._rip_htoa_unit = engine._rip_htoa_unit  # type: ignore[method-assign]
    try:
        stopped._stage_htoa(stop_ctx)
    except RuntimeError as exc:
        assert 'HTOA extract failed' in str(exc)
    else:
        raise AssertionError('Stop Disc on Failed Track should abort after HTOA failure')
