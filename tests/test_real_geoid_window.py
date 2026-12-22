"""Repeated single heights must not open the geoid file again, and must keep the same values."""
from pathlib import Path
import shutil

import numpy as np
import pytest
import rasterio

from dopplergeist.data_access import CachedTerrain, DataUnavailable

GEOID = Path(__file__).parent / "fixtures/real_egm2008_california.tif"  # cut from the public EGM2008 grid


@pytest.fixture
def terrain(tmp_path):
    (tmp_path / "tileList.txt").write_text("Copernicus_DSM_COG_30_N37_00_W122_00_DEM/\n")
    shutil.copy(GEOID, tmp_path / "geoid.tif")
    return CachedTerrain(tmp_path, offline=True, geoid_path=tmp_path / "geoid.tif", adopt_existing=True)


def test_nearby_points_read_the_file_once_and_far_points_stay_correct(terrain, monkeypatch):
    opened, original = [], rasterio.open
    monkeypatch.setattr(rasterio, "open", lambda *args, **kwargs: opened.append(args) or original(*args, **kwargs))
    near = [(37.66 + step * 1e-3, -121.78 - step * 1e-3) for step in range(100)]
    values = [terrain._raster_sample(terrain.geoid_path, np.array([lat]), np.array([lon]))[0] for lat, lon in near]
    assert len(opened) == 1
    far = (38.9, -120.7)
    values.append(terrain._raster_sample(terrain.geoid_path, np.array([far[0]]), np.array([far[1]]))[0])
    assert len(opened) == 2
    with original(GEOID) as raster:
        expected = [value[0] for value in raster.sample([(lon, lat) for lat, lon in near + [far]])]
    assert values == expected and len(set(values)) > 5


def test_a_point_outside_the_file_is_still_refused(terrain):
    terrain._raster_sample(terrain.geoid_path, np.array([37.66]), np.array([-121.78]))
    with pytest.raises(DataUnavailable, match="extent"):
        terrain._raster_sample(terrain.geoid_path, np.array([0.]), np.array([0.]))
