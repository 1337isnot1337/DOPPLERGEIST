"""Track motion estimated from noisy reports: recorded traces and closed-form controls."""
import json
from pathlib import Path

import numpy as np
from numpy.testing import assert_allclose
import pandas as pd
import pytest

from dopplergeist import tracks
from dopplergeist.geometry import Track, ecef, velocity_ecef
from dopplergeist.tracks import _motion_correction, _segment_motion, _segment_velocity

COLUMNS = ("time_s", "lat", "lon", "alt_m")


def recorded_segments():
    """Unaltered ADS-B segments, with their reported velocity in east, north and up."""
    path = Path(__file__).parent / "data/real-cpa-clock-tracks.json"
    for case in json.loads(path.read_text())["cases"]:
        saved = {name: np.array(case["track"][name], dtype=float)
                 for name in ("time", "lat", "lon", "altitude", "velocity")}
        axes = [velocity_ecef(saved["lat"], saved["lon"], *np.eye(3)[i]) for i in range(3)]
        yield pd.DataFrame({"time_s": saved["time"], "lat": saved["lat"], "lon": saved["lon"],
                            "alt_m": saved["altitude"],
                            **{name: np.sum(saved["velocity"]*axis, axis=1)
                               for name, axis in zip(("east_mps", "north_mps", "up_mps"), axes)}})


def reported_track(rows):
    return Track("reported", *(rows[name].to_numpy() for name in COLUMNS), velocity=_segment_velocity(rows)[0])


def estimated_track(rows):
    lat, lon, altitude, velocity, _ = _segment_motion(rows)
    return Track("estimated", rows.time_s.to_numpy(), lat, lon, altitude, velocity=velocity)


def test_recorded_velocities_left_out_of_the_track_are_predicted_better():
    errors = {"reported": [], "estimated": []}
    for rows in recorded_segments():
        if len(rows) < 30:
            continue
        held = np.zeros(len(rows), dtype=bool)
        held[2:-2:5] = True
        truth = rows[held]
        expected = velocity_ecef(*(truth[name].to_numpy(dtype=float)
                                   for name in ("lat", "lon", "east_mps", "north_mps", "up_mps")))
        for name, build in (("reported", reported_track), ("estimated", estimated_track)):
            error = build(rows[~held]).speed_vector(truth.time_s.to_numpy())-expected
            errors[name].extend(np.linalg.norm(error, axis=1))
    before, after = (np.quantile(errors[name], [.5, .9]) for name in ("reported", "estimated"))
    assert len(errors["reported"]) > 100
    assert np.all(after < .75*before), (before, after)


def test_correction_solves_the_stated_least_squares_problem(monkeypatch):
    monkeypatch.setattr(tracks, "_ROBUST_PASSES", 0)
    elapsed = np.array([0., 1.3, 4., 4.4, 9.])
    position = np.array([[0.], [90.], [280.], [260.], [640.]])
    velocity = np.array([[70.], [64.], [71.], [0.], [69.]])
    measured = np.array([True, True, True, False, True])
    q, rows, right = 1.5, [], []
    for i in range(5):
        for column, sigma, used in ((2*i, 10., True), (2*i+1, 1., measured[i])):
            if used:
                rows.append(np.eye(10)[column]/sigma)
                right.append((position if column % 2 == 0 else velocity)[i, 0]/sigma)
    for i, dt in enumerate(np.diff(elapsed)):
        covariance = q**2*np.array([[dt**3/3, dt**2/2], [dt**2/2, dt]])
        whiten = np.linalg.inv(np.linalg.cholesky(covariance))
        unit = np.eye(10)
        rows.extend(whiten @ np.stack((unit[2*i+2]-unit[2*i]-dt*unit[2*i+1], unit[2*i+3]-unit[2*i+1])))
        right.extend((0., 0.))
    solution = np.linalg.lstsq(np.array(rows), np.array(right), rcond=None)[0]
    moved, turned = _motion_correction(elapsed, position, velocity, measured, q)
    assert_allclose((position+moved)[:, 0], solution[::2], atol=1e-6)
    assert_allclose((velocity+turned)[:, 0], solution[1::2], atol=1e-6)


@pytest.fixture(scope="module")
def recorded():
    rows = next(rows for rows in recorded_segments() if len(rows) >= 60
                and not len(reported_track(rows)._unsupported_motion_intervals(343.)))
    return rows.iloc[:60].reset_index(drop=True)


def test_one_wrong_position_does_not_spoil_a_recorded_track(recorded):
    wrong = recorded.copy()
    wrong.loc[30, "lat"] += .03  # 3.3 km
    assert len(reported_track(wrong)._unsupported_motion_intervals(343.))
    repaired, clean = estimated_track(wrong), estimated_track(recorded)
    repaired.validate_motion_support(343.)
    times = np.linspace(recorded.time_s.iloc[0], recorded.time_s.iloc[-1], 500)
    assert np.linalg.norm(repaired.speed_vector(times)-clean.speed_vector(times), axis=1).max() < 5
    assert np.linalg.norm(repaired.position(times)-clean.position(times), axis=1).max() < 30


def test_contradictory_positions_stay_as_reported(recorded):
    wrong = recorded.copy()
    wrong.loc[1::2, "alt_m"] += 960.  # Every other sample at another altitude.
    lat, lon, altitude, _, _ = _segment_motion(wrong)
    assert np.array_equal(lat, wrong.lat) and np.array_equal(lon, wrong.lon)
    assert np.array_equal(altitude, wrong.alt_m)
    with pytest.raises(ValueError, match="non_subsonic_motion"):
        estimated_track(wrong).validate_motion_support(343.)


def test_uniform_motion_is_not_changed():
    elapsed = np.arange(0., 60., 5.)
    lat, lon, altitude = np.full(12, 40.), -100+elapsed*6e-4, np.full(12, 1000.)
    rows = pd.DataFrame({"time_s": elapsed, "lat": lat, "lon": lon, "alt_m": altitude})
    estimated = _segment_motion(rows)
    assert_allclose(ecef(*estimated[:3]), ecef(lat, lon, altitude), atol=.05)
