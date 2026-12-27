"""Labels and the short list of places, on aircraft and rows of real searches."""
import json
from pathlib import Path

import pytest

from dopplergeist.job_summary import result_lines
from dopplergeist.places import aircraft_label, distinct_places, us_registration

DATA = json.loads((Path(__file__).parent / "data/real-coarse-rows-n2933a.json").read_text())
CANDIDATES = [{"flight_ids": [flight] * curves, "lat": lat, "lon": lon, "score": score}
              for flight, curves, lat, lon, score in DATA["rows"]]


@pytest.mark.parametrize("address,registration", [
    # Aircraft recorded at Livermore, https://doi.org/10.5281/zenodo.24075029
    ("a30361", "N2933A"), ("abcd86", "N86LP"), ("ad09eb", "N9393T"), ("a4bdd5", "N4040"), ("a4af95", "N4004R"),
    ("a09c49", "N1387U"), ("a95163", "N7RR"), ("ad7233", "N9658K"),
    ("a00001", "N1"), ("a00003", "N1AA"), ("a00259", "N1ZZ"), ("adf7c7", "N99999"),
    ("a00000", None), ("adf7c8", None), ("3c65ae", None), ("~2b9f8", None), ("", None),
])
def test_us_addresses_give_the_registration(address, registration):
    assert us_registration(address) == registration


def test_labels_keep_the_address():
    assert aircraft_label("a30361:7") == "N2933A (a30361)"
    assert aircraft_label("3c65ae:0") == "3c65ae"
    assert aircraft_label("a4bdd5@v2026.05.17-planes-readsb-staging-0:12") == "N4040 (a4bdd5)"


def test_the_list_names_other_aircraft_and_the_terminal_shows_it():
    places = distinct_places(CANDIDATES)
    assert places[0] == {"rank": 1, "distance_m": 0} and len(places) == 6
    chosen = [CANDIDATES[place["rank"] - 1] for place in places]
    assert "a30361:7" not in {row["flight_ids"][0] for row in CANDIDATES[:10]}
    assert "a30361:7" in {row["flight_ids"][0] for row in chosen}
    result = {"job_id": "0" * 32, "status": "inconclusive", "candidates": CANDIDATES}
    text = "\n".join(result_lines(result))
    assert "aircraft N2933A (a30361), " in text and " km from the first" in text
    assert distinct_places([]) == []
