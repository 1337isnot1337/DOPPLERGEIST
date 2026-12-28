"""Preparation and cache guards on the two archived, unmodified ADSB.lol traces."""
from contextlib import closing, contextmanager
import sqlite3

import pytest

from dopplergeist import data_access as access
from test_real_native_index_staging import CLASSES, COVERAGE, FIXTURES, sources


def test_archive_staging_requires_a_string_icao():
    trace = access._load_archive_trace(FIXTURES[0].read_bytes(), 64 * 1024**2)
    frame = access.adsblol_frame(trace)
    # Check the type gate before any lookup. These are objects from the
    # recorded member, not replacement observations or generated traces.
    for value in (trace, trace["trace"], trace["timestamp"], None):
        assert access._canonical_archive_rows(value, frame, CLASSES) is None
    assert access._canonical_archive_rows(trace["icao"], frame, CLASSES) is not None


def test_parallel_preparation_preserves_rows_and_releases_failed_cursors(tmp_path, monkeypatch):
    frames = [access._decode_archive_frame(p.read_bytes(), 64 * 1024**2) for p in FIXTURES]
    index = access.FlightIndex.build(tmp_path / "recorded.sqlite", frames, sources=sources(),
                                     coverage=COVERAGE, class_map=CLASSES, max_gap_s=5)
    # A small gap yields several real batches without duplicating observations.
    monkeypatch.setattr(access, "_PREPARE_PARALLEL_THRESHOLD", 1)
    original_pool, submitted = access._index_pool, []

    @contextmanager
    def observed(*args, **kwargs):
        with original_pool(*args, **kwargs) as pool:
            submit = pool.submit

            def record(*args, **kwargs):
                job = submit(*args, **kwargs)
                submitted.append(job)
                return job

            pool.submit = record
            yield pool

    monkeypatch.setattr(access, "_index_pool", observed)
    with closing(sqlite3.connect(":memory:")) as db:
        with closing(index.connect()) as source:
            source.backup(db)
        query = "SELECT * FROM prepared_tracks ORDER BY id"
        expected = db.execute(query).fetchall()
        result = access.FlightIndex._prepare_tracks(db, workers=2)
        assert len(submitted) > 1 and all(job.result() is not None for job in submitted)
        assert result == index.report["prepared_tracks"]
        assert db.execute(query).fetchall() == expected
        # A mismatched checksum must abort even if the original observations
        # are readable. This change is confined to the in-memory test copy.
        db.execute("UPDATE segments SET payload_hash=? WHERE id=?", (expected[-1][1], expected[0][0]))
        with pytest.raises(access.DataUnavailable, match="Corrupt flight payload"):
            access.FlightIndex._prepare_tracks(db, workers=2)
        db.execute("DROP TABLE segments")  # no suspended read statement
