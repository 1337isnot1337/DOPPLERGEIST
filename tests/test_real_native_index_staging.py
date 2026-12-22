"""Compare staging on unchanged recorded traces; no generated observations."""
from pathlib import Path
import tarfile

import pytest

from dopplergeist import data_access as access


FIXTURES = [Path(__file__).parent / "fixtures" / f"real-native-index-{i:02d}.json.gz" for i in (1, 2)]
CLASSES = {"B190": "turbine", "C72R": "piston"}
COVERAGE = {"bounds": [-180, -90, 180, 90], "time_range_s": [1778976000, 1779062400],
            "all_aircraft": False, "aircraft_policy": "selected_nonjet_subset",
            "selection": "Two original native traces; incomplete source coverage"}


def batches(paths):
    return [access._archive_nonjet_staging(
        access._decode_archive_frame(path.read_bytes(), 64 * 1024**2), CLASSES) for path in paths]


def sources():
    return [{"path": str(path), "sha256": access.sha256(path), "bytes": path.stat().st_size} for path in FIXTURES]


@pytest.mark.parametrize("order", ["forward", "reverse", "repeated_delivery"])
def test_native_staging_preserves_all_segments_bounds_and_prepared_payloads(tmp_path, monkeypatch, order):
    monkeypatch.setattr(access, "_index_workers", lambda: 1)
    paths = FIXTURES[::-1] if order == "reverse" else FIXTURES
    if order == "repeated_delivery":
        paths = paths + [paths[0]]
    values = []
    for compressed in (False, True):
        index = access.FlightIndex.build(tmp_path / f"{compressed}.sqlite", batches(paths),
            sources=sources(), coverage=COVERAGE, class_map=CLASSES, prepared=True,
            compressed_staging=compressed)
        with index.connect() as db:
            tables = [db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                      for table in ("segments", "spatial", "prepared_tracks")]
        assert tables[0] and tables[2]
        assert index.coverage_for(COVERAGE["bounds"], COVERAGE["time_range_s"])["scope_complete"] is False
        values.append((tables, index.report))
    assert values[0] == values[1]


@pytest.mark.parametrize("compressed", [False, True])
def test_real_trace_sample_budget_failure_publishes_no_index(tmp_path, monkeypatch, compressed):
    monkeypatch.setattr(access, "_index_workers", lambda: 1)
    path = tmp_path / "limited.sqlite"
    with pytest.raises(access.DataUnavailable, match="sample memory limit"):
        access.FlightIndex.build(path, batches(FIXTURES), sources=sources(), coverage=COVERAGE,
            class_map=CLASSES, prepared=True, compressed_staging=compressed, max_flight_samples=1)
    assert not path.exists() and not path.with_suffix(".building").exists()


def test_mixed_aircraft_native_batch_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "_index_workers", lambda: 1)
    first, second = batches(FIXTURES)
    mixed = (first[0] + second[0], first[1] + second[1], {})
    path = tmp_path / "mixed.sqlite"
    with pytest.raises(access.DataUnavailable, match="multiple aircraft"):
        access.FlightIndex.build(path, [mixed], sources=sources(), coverage=COVERAGE,
            class_map=CLASSES, prepared=True, compressed_staging=True)
    assert not path.exists() and not path.with_suffix(".building").exists()


def contents(index):
    with index.connect() as db:
        return db.execute(
            "SELECT s.name,s.start,s.end,s.payload,s.payload_hash,r.west,r.east,r.south,r.north,"
            "p.source_hash,p.payload,p.payload_hash FROM segments s JOIN spatial r ON r.id=s.id "
            "LEFT JOIN prepared_tracks p ON p.id=s.id ORDER BY s.name").fetchall()


@pytest.mark.parametrize("workers", [1, 2])
@pytest.mark.parametrize("case", ["complete", "excluded_type", "repeated_delivery"])
def test_archive_build_matches_staged_build(tmp_path, monkeypatch, workers, case):
    monkeypatch.setattr(access, "_index_workers", lambda: workers)
    paths = FIXTURES[::-1] + ([FIXTURES[1]] if case == "repeated_delivery" else [])
    classes = {"B190": "turbine"} if case == "excluded_type" else CLASSES
    archive = tmp_path / "day.tar"
    with tarfile.open(archive, "w") as tar:
        for path in paths:
            tar.add(path, "traces/00/trace_full_" + path.name.removesuffix(".gz"))
    common = dict(sources=sources(), coverage=COVERAGE, class_map=classes)
    staged = access.FlightIndex.build(tmp_path / "staged.sqlite", access.archive_staging([archive], classes),
                                      prepared=True, compressed_staging=True, **common)
    direct = access.FlightIndex.build_archive(tmp_path / "direct.sqlite", [archive], **common)
    assert contents(direct) == contents(staged) != []
    assert direct.report == staged.report


def test_archive_build_enforces_the_sample_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(access, "_index_workers", lambda: 1)
    archive, path = tmp_path / "day.tar", tmp_path / "limited.sqlite"
    with tarfile.open(archive, "w") as tar:
        tar.add(FIXTURES[0], "traces/00/trace_full_real.json")
    with pytest.raises(access.DataUnavailable, match="sample memory limit"):
        access.FlightIndex.build_archive(path, [archive], sources=sources(), coverage=COVERAGE,
                                         class_map=CLASSES, max_flight_samples=1)
    assert not path.exists() and not path.with_suffix(".building").exists()
