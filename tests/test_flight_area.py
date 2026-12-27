"""An overview index checked against the ADSB.lol archive of 17 May 2026.

The files keep the published rows of ten confirmed non-jets near a box on the Gulf
coast: an overview of half an hour, and traces cut to the minutes around the
time window. The tests pack them into a split archive like that of a whole day.
"""
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import tarfile

import numpy as np
import pytest

from dopplergeist import data_access, flight_area
from dopplergeist.data_access import DataUnavailable, FlightCache

DATA = Path(__file__).parent / "data" / "flight-archive-2026-05-17"
DAY, DAY_START = "2026-05-17", 1778976000.0
TAG = "v2026.05.17-planes-readsb-staging-0"
BOX = [-87.92, 30.245, -87.52, 30.645]
TIMES = [1779039360.0, 1779039960.0]  # 17:36 to 17:46 UTC
INSIDE = {"a555b7", "a86a08", "ac0fa7", "ae7423"}


@pytest.fixture(autouse=True)
def small_day(monkeypatch):
    # Almost every aircraft of this small archive is in reach.
    monkeypatch.setattr(flight_area, "MAX_SHARE", 1)
    monkeypatch.setattr("dopplergeist.data_access._index_workers", lambda: 1)


def saved_day(root, overview=DATA / "35.bin.ttf"):
    """Write the cache folder of a downloaded day. Its archive has two parts."""
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as archive:
        for path in sorted(DATA.glob("trace_full_*.json")):
            archive.add(path, f"./traces/{path.stem[-2:]}/{path.name}")
            if overview and path.stem.endswith("a86a08"):
                archive.add(overview, "./heatmap/35.bin.ttf")
    raw, folder, assets = stream.getvalue(), root / DAY / "staging-0", []
    folder.mkdir(parents=True)
    for suffix, part in (("aa", raw[:27001]), ("ab", raw[27001:])):
        (folder / f"{TAG}.tar.{suffix}").write_bytes(part)
        assets.append({"name": f"{TAG}.tar.{suffix}", "size": len(part), "browser_download_url": "unused",
                       "digest": "sha256:" + hashlib.sha256(part).hexdigest()})
    (folder / "release.json").write_text(json.dumps({"tag_name": TAG, "assets": assets}))
    types = (DATA / "icao_aircraft_types.js").read_bytes()
    (root / "icao_aircraft_types.js").write_bytes(types)
    (root / "icao_aircraft_types.js.sha256.json").write_text(json.dumps({"sha256": hashlib.sha256(types).hexdigest()}))
    return FlightCache(root, offline=True), folder


def tracks(index):
    """Flight segments with a position in the box during the time window; a query also returns others."""
    found = {}
    for track in index.query(BOX, TIMES):
        use = (track.time >= TIMES[0]) & (track.time <= TIMES[1])
        use &= (track.lon >= BOX[0]) & (track.lon <= BOX[2]) & (track.lat >= BOX[1]) & (track.lat <= BOX[3])
        if use.any():
            found[track.id] = track
    return found


def test_area_index_has_the_same_flights_as_the_index_of_the_day(tmp_path):
    cache, folder = saved_day(tmp_path)
    seen = []
    area = cache.acquire_day(DAY, area=(BOX, TIMES), progress_callback=lambda **details: seen.append(details["phase"]))
    day = cache.acquire_day(DAY)
    assert area.path.name.startswith("area-v") and day.path.name.startswith("nonjet-v")
    assert "selecting_aircraft_in_reach" in seen
    expected, found = tracks(day), tracks(area)
    assert {name.split("@")[0] for name in expected} == INSIDE and found.keys() == expected.keys()
    for name, track in expected.items():
        assert found[name].typecode == track.typecode
        for field in ("time", "lat", "lon", "altitude", "velocity"):
            np.testing.assert_array_equal(getattr(found[name], field), getattr(track, field))
    assert len(list(folder.glob("*.tar.a?"))) == 2  # The archive stays for other areas and times.


def test_progress_tells_how_much_of_the_archive_was_read(tmp_path):
    cache, folder = saved_day(tmp_path)
    size = sum(path.stat().st_size for path in folder.glob("*.tar.a?"))
    for area in ((BOX, TIMES), None):  # An index of the whole day would also serve the area.
        seen = []
        cache.acquire_day(DAY, area=area, progress_callback=lambda **details: seen.append(details))
        read = [(report["bytes_done"], report["bytes_total"]) for report in seen if report["phase"] == "decoding_archive"]
        assert len(read) > 3 and read == sorted(read) and read[0][0] > 0
        assert read[-1][0] == read[-1][1] and {total for _, total in read} == {read[-1][1]}
        assert read[-1][1] == size if area is None else read[-1][1] < size


@pytest.mark.parametrize("area", [None, (BOX, TIMES)])
def test_an_index_of_an_equivalent_earlier_version_is_used(tmp_path, monkeypatch, area):
    cache, folder = saved_day(tmp_path)
    built = cache.acquire_day(DAY, area=area)
    current, earlier = built.report["normalizer_sha256"], "e" * 64
    old = built.path.with_name(built.path.name.replace(current[:12], earlier[:12]))
    built.path.rename(old)
    with sqlite3.connect(old) as db:
        db.execute("UPDATE metadata SET value=?", (json.dumps({**built.report, "normalizer_sha256": earlier}),))

    monkeypatch.setitem(data_access._EQUIVALENT_NORMALIZERS, current, (earlier,))
    assert cache.acquire_day(DAY, area=area).path == old
    monkeypatch.setitem(data_access._EQUIVALENT_NORMALIZERS, current, ())
    assert cache.acquire_day(DAY, area=area).path == built.path


def test_only_the_traces_in_reach_are_read(tmp_path):
    _, folder = saved_day(tmp_path)
    archives = sorted(folder.glob("*.tar.a?"))
    everything = {path.read_bytes() for path in DATA.glob("trace_full_*.json")}
    west = [BOX[0], BOX[1], -87.8, BOX[3]]
    spans = flight_area.traces_in_reach(archives, DAY_START, west, [TIMES[0], TIMES[0] + 60])
    read = set(flight_area.read_spans(archives, spans))
    assert read < everything and (DATA / "trace_full_ac0fa7.json").read_bytes() in read
    # The first part ends inside a file, which must come back whole.
    spans = flight_area.traces_in_reach(archives, DAY_START, [-89, 29, -86, 32], TIMES)
    assert set(flight_area.read_spans(archives, spans)) == everything


def test_another_area_or_time_gets_its_own_index(tmp_path):
    cache, _ = saved_day(tmp_path)
    first = cache.acquire_day(DAY, area=(BOX, TIMES))
    coverage = first.report["coverage"]
    assert coverage["bounds"] == BOX and coverage["time_range_s"] == TIMES and not coverage["all_aircraft"]
    inside = ([BOX[0] + .05, *BOX[1:]], [TIMES[0] + 60, TIMES[1]])
    assert cache.acquire_day(DAY, area=inside).path == first.path
    for area in (([BOX[0], BOX[1], BOX[2] + .01, BOX[3]], TIMES), (BOX, [TIMES[0], TIMES[1] + 1])):
        assert not first.coverage_for(*area)["scope_complete"]
        other = cache.acquire_day(DAY, area=area)
        assert other.path != first.path and other.contains_scope(*area)
        assert not other.coverage_for(*area)["scope_complete"]


def test_an_index_of_the_whole_day_serves_every_area(tmp_path):
    cache, folder = saved_day(tmp_path)
    day = cache.acquire_day(DAY)
    for archive in folder.glob("*.tar.*"):
        archive.unlink()
    assert cache.acquire_day(DAY, area=(BOX, TIMES)).path == day.path
    assert not list(folder.glob("area-v*"))


@pytest.mark.parametrize("overview", [None, DATA / "trace_full_ac0fa7.json"], ids=["missing", "unreadable"])
def test_without_a_usable_overview_the_whole_day_is_indexed(tmp_path, overview):
    cache, folder = saved_day(tmp_path, overview)
    index = cache.acquire_day(DAY, area=(BOX, TIMES))
    assert index.path.name.startswith("nonjet-v") and index.report["coverage"]["bounds"] == [-180, -90, 180, 90]
    assert not list(folder.glob("area-v*"))


def test_the_whole_day_is_indexed_when_the_overviews_do_not_cover_the_time_or_most_aircraft_are_needed(tmp_path, monkeypatch):
    _, folder = saved_day(tmp_path)
    archives = sorted(folder.glob("*.tar.a?"))
    assert flight_area.traces_in_reach(archives, DAY_START, BOX, TIMES)
    # The next half hour has no overview in this archive.
    assert flight_area.traces_in_reach(archives, DAY_START, BOX, [TIMES[0], TIMES[1] + 1800]) is None
    monkeypatch.setattr(flight_area, "MAX_SHARE", 1 / 3)
    assert flight_area.traces_in_reach(archives, DAY_START, BOX, TIMES) is None


def test_overview_does_not_certify_the_search_even_inside_its_box(tmp_path):
    from dopplergeist.automatic import _coverage

    cache, _ = saved_day(tmp_path)
    index = cache.acquire_day(DAY, area=(BOX, TIMES))
    for times in (TIMES, [TIMES[0]] * 2):
        source = index.coverage_for(BOX, times)
        assert index.contains_scope(BOX, times) and not source["scope_complete"]
        assert source["source"]["aircraft_policy"] == "confirmed_nonjet"
        search = {"data_coverage": [source], "data_scope_complete": source["scope_complete"]}
        coverage = _coverage({"search": {"coverage": "regional"}}, search, {})
        assert coverage["data_status"] == "partial"
        assert any("sampled positions" in line for line in coverage["limitations"])
    daily = cache.acquire_day(DAY)
    assert daily.coverage_for(BOX, TIMES)["scope_complete"]
    assert cache.acquire_day(DAY, area=(BOX, TIMES)).path == daily.path


def test_empty_selection_uses_daily_fallback(tmp_path):
    cache, _ = saved_day(tmp_path)
    # The archive only contains published observations near the Gulf coast.
    index = cache.acquire_day(DAY, area=([-122, 37, -121, 38], TIMES))
    assert index.path.name.startswith("nonjet-v")


@pytest.mark.parametrize("field", ["release_tag", "aircraft_policy", "overview_sha256"])
def test_cached_overview_checks_source_and_policy(tmp_path, field):
    cache, _ = saved_day(tmp_path)
    index = cache.acquire_day(DAY, area=(BOX, TIMES))
    del index.report["coverage"][field]
    with sqlite3.connect(index.path) as db:
        db.execute("UPDATE metadata SET value=?", (json.dumps(index.report),))
    with pytest.raises(DataUnavailable, match="metadata"):
        cache.acquire_day(DAY, area=(BOX, TIMES))


def test_operator_must_opt_in(tmp_path):
    from dopplergeist.cli import operator_config

    path = tmp_path / "config.json"
    path.write_text("{}")
    assert "flight_index_scope" not in operator_config(path, False)
    for name in ("daily", "overview"):
        path.write_text(json.dumps({"flight_index_scope": name}))
        assert operator_config(path, False)["flight_index_scope"] == name
    path.write_text(json.dumps({"flight_index_scope": "fast"}))
    with pytest.raises(ValueError, match="flight_index_scope"):
        operator_config(path, False)


def test_short_recording_in_gap_uses_daily_fallback(tmp_path):
    import gzip
    # Keep published samples but drop twenty 10-second steps in the middle.
    raw = gzip.decompress((DATA / "35.bin.ttf").read_bytes())
    rows = np.frombuffer(raw, dtype="<u4").reshape(-1, 4)
    count = rows[0, 0]
    starts = rows[:count, 0]
    assert count == 180
    blocks = np.split(rows, starts)[1:]
    retained = blocks[:48] + blocks[68:]
    directory = rows[:len(retained)].copy()
    directory[:, 0] = len(retained) + np.cumsum([0] + [len(block) for block in retained[:-1]])
    excerpt = tmp_path / "gap.bin.ttf"
    excerpt.write_bytes(gzip.compress(np.vstack([directory, *retained]).tobytes()))
    _, folder = saved_day(tmp_path, excerpt)
    archives = sorted(folder.glob("*.tar.a?"))
    short_window = [TIMES[0] + 200, TIMES[0] + 210]
    assert flight_area.traces_in_reach(archives, DAY_START, BOX, short_window) is None


def test_oversized_or_malformed_overview_uses_daily_fallback(tmp_path, monkeypatch):
    _, folder = saved_day(tmp_path)
    archives = sorted(folder.glob("*.tar.a?"))
    monkeypatch.setattr(flight_area, "MAX_OVERVIEW_BYTES", (DATA / "35.bin.ttf").stat().st_size)
    assert flight_area.traces_in_reach(archives, DAY_START, BOX, TIMES) is None
