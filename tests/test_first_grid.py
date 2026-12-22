import pytest

from dopplergeist import automatic
from dopplergeist.geography import profile_for_search


@pytest.mark.parametrize("bounds,spacing", [
    ([-122.0, 37.55, -121.6, 37.85], 1000.0),  # the Livermore recordings
    ([-91.6, 36.9, -87.4, 42.6], 1000.0),  # Illinois
    ([-124.5, 32.5, -114.1, 42.0], 2000.0),  # California
    (profile_for_search({"coverage": "conus"}).bounds_wsen, 2000.0),
])
def test_large_areas_get_a_coarser_first_grid(bounds, spacing):
    assert automatic._search_budget({}, bounds).spacing_m == spacing
    assert automatic._search_budget({"search_budget": {"top_k": 7}}, bounds).spacing_m == spacing
    assert automatic._search_budget({"search_budget": {"spacing_m": 1500}}, bounds).spacing_m == 1500
    # The refinement step stays smaller than the first grid.
    assert automatic._search_budget({"search_budget": {"refine_spacing_m": 1500}}, bounds).spacing_m == 2000


def test_result_names_a_coarse_first_grid():
    request, search = {"search": {"coverage": "conus"}}, {"tiles_total": 1, "tiles_completed": 1}
    note = "The points of the first search grid were 2 km apart, "
    assert any(note in text for text in automatic._coverage(request, dict(search, first_grid_spacing_m=2000.0), {})["limitations"])
    assert not any("first search grid" in text for text in
                   automatic._coverage(request, dict(search, first_grid_spacing_m=1000.0), {})["limitations"])
