"""Real traces of propeller aircraft need a type table that names them."""

import csv
import json
from pathlib import Path

import pytest

from dopplergeist import pipeline
from dopplergeist.tracks import load_tracks

DATA = Path(__file__).parent / "data" / "flight-archive-2026-05-17"
TRACES = sorted(DATA.glob("trace_full_*.json"))


@pytest.fixture
def jets_only(tmp_path):
    """The layout of the type table published with the November 2026 checkpoint."""
    text = (DATA / "icao_aircraft_types.js").read_text()
    types = json.loads(text[text.index("{"):text.rindex("}") + 1])
    path = tmp_path / "type-database.csv"
    with path.open("w", newline="") as stream:
        table = csv.writer(stream)
        table.writerow(["designator", "engine_type"])
        for code, value in types.items():
            description = value["desc"] if isinstance(value, dict) else value[2]
            table.writerow([code, "Jet" if description.endswith("J") else "Other/unknown"])
    return path


@pytest.mark.parametrize("trace", TRACES, ids=lambda path: path.stem)
def test_the_icao_list_names_propeller_aircraft(trace, jets_only):
    tracks, report = load_tracks(trace, type_database=DATA / "icao_aircraft_types.js")
    assert tracks and {track.aircraft_class for track in tracks} <= {"piston", "turbine"}
    assert not report["unknown_types_excluded"]

    tracks, report = load_tracks(trace, type_database=jets_only)
    assert not tracks and len(report["unknown_types_excluded"]) == 1


def test_run_names_the_type_table_as_the_cause(tmp_path, monkeypatch, jets_only):
    # The measurement is replaced, so the recording is only a path here.
    fit = {"detected": True, "cpa_receive_s": 30.0, "speed_mps": 60.0, "slant_m": 1000.0, "f0_hz": 100.0}
    monkeypatch.setattr(pipeline, "measure", lambda *args: (None, None, fit))
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"audio": str(TRACES[0]), "tracks": [str(TRACES[0])], "terrain": {"constant_m": 0},
                                  "events": [{"start_s": 0, "end_s": 60}]}))
    with pytest.raises(ValueError, match="engine type of 1 aircraft is not known.*--types"):
        pipeline.run(config, tmp_path / "out", type_database=jets_only)
