# SPDX-License-Identifier: GPL-3.0-or-later
"""Rip log outcome footer."""

from __future__ import annotations

from ready2rip.rip.riplog import RipLog


def test_riplog_outcome_footer() -> None:
    log = RipLog()
    log.verify_accuraterip = True
    log.set_outcome(
        secure_ok=True,
        db_verified=False,
        archival_ok=True,
        summary='Secure OK · not in AccurateRip',
    )
    log.finish()
    text = log.render()
    assert 'require AR match' not in text
    assert 'strict Secure' not in text
    assert 'Outcome: Pass OK · Secure OK · not DB-verified (not in AccurateRip)' in text
    assert '(Secure OK · not in AccurateRip)' not in text


def test_riplog_outcome_fail() -> None:
    log = RipLog()
    log.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=False,
        summary='Pass fail',
    )
    log.finish(error='AccurateRip error on track(s) 1')
    text = log.render()
    assert 'Outcome: Pass FAIL' in text
    assert '(Pass fail)' not in text
    assert 'not Secure OK' in text
    # Outcome precedes the Errors line (no “No errors” above FAIL).
    assert text.index('Outcome: Pass FAIL') < text.index('Errors occurred:')
    assert 'No errors occurred' not in text


def test_riplog_outcome_legacy_normal_not_labeled_burst() -> None:
    log = RipLog()
    log.rip_mode = 'archival'
    log.burst_mode = False
    log.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=False,
        summary='Secure extract',
    )
    log.finish()
    text = log.render()
    assert 'Outcome: Pass FAIL · not Secure OK ·' in text
    assert '(Secure extract)' not in text
    assert 'Normal' not in text
    assert 'burst' not in text.lower().split('outcome:')[1].split('\n')[0]


def test_riplog_outcome_intentional_burst() -> None:
    from ready2rip.rip.riplog import TrackLogEntry

    log = RipLog()
    log.rip_mode = 'burst'
    log.burst_mode = True
    entry = TrackLogEntry(number=1)
    entry.extract_mode = 'burst (-Z)'
    entry.had_errors = False
    entry.status = 'OK'
    log.tracks.append(entry)
    log.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=True,
        summary='Burst (no error recovery)',
    )
    log.finish()
    text = log.render()
    assert 'Outcome: Pass OK · Burst (no error recovery) ·' in text
    assert '(Burst (no error recovery))' not in text
    assert 'paranoia disabled' in text
    assert 'Secure paranoia failed' not in text
    assert 'There were errors on track(s)' not in text
    assert 'burst fallback' not in text.lower()


def test_riplog_outcome_prints_summary_that_adds_a_reason() -> None:
    log = RipLog()
    log.set_outcome(
        secure_ok=False,
        db_verified=False,
        archival_ok=False,
        summary='AccurateRip error on track 1',
    )
    log.finish(error='AccurateRip error on track 1')
    text = log.render()
    assert (
        'Outcome: Pass FAIL · not Secure OK · not DB-verified (AccurateRip error on track 1)'
        in text
    )
