"""Emission times on a curved subsonic track where Newton's method never settles."""
import numpy as np
from numpy.testing import assert_allclose, assert_array_equal
import pytest
from scipy.optimize import brentq

from dopplergeist import native_acoustic
from dopplergeist.geometry import AcousticSupportError, Track, ecef, velocity_ecef

RECEIVE = 18.13163754796363


def curved_track():
    lat, lon = np.full(3, 40.), -100+np.array([0., .029, -.001])
    velocity = velocity_ecef(lat, lon, np.array([-240., -170., -120.]), np.array([80., -80., -100.]), np.zeros(3))
    return Track("curve", np.array([0., 20., 40.]), lat, lon, np.full(3, 1000.), velocity=velocity)


def observer_and_equation(track):
    # Any receiver in the search range may be tried, so solve for all of them.
    observer = next(point for point in (ecef(40., -100+k*1e-3, 0.) for k in range(-60, 60))
                    if newton_alternates(track, point))

    def equation(emission, receive):
        return emission-receive+np.linalg.norm(track.position(emission)-observer)/343.
    return observer, equation


def newton_alternates(track, observer):
    if not track.time[0]+np.linalg.norm(track.xyz[0]-observer)/343. < RECEIVE:
        return False
    emission = np.clip(RECEIVE-np.linalg.norm(track.position(RECEIVE)-observer)/343., 0., 40.)
    for _ in range(200):
        delta = track.position(emission)-observer
        distance = np.linalg.norm(delta)
        slope = 1+delta @ track.speed_vector(emission)/distance/343.
        step = (emission-RECEIVE+distance/343.)/slope
        emission = np.clip(emission-step, 0., 40.)
    return abs(step) > 1e-3


@pytest.mark.parametrize("native", [True, False])
def test_alternating_newton_steps_are_recovered(monkeypatch, native):
    if not native:
        monkeypatch.setattr(native_acoustic, "_native", None)
    track = curved_track()
    track.validate_motion_support(343.)
    observer, equation = observer_and_equation(track)
    receive = RECEIVE+np.array([-.5, -.1, 0., .1, .5])
    factor, emission, distance = track.acoustic(receive, observer)
    expected = [brentq(equation, 0., 40., args=(time,), xtol=1e-13) for time in receive]
    assert_allclose(emission, expected, rtol=0, atol=2e-7)
    delta = track.position(emission)-observer
    assert_allclose(distance, np.linalg.norm(delta, axis=1), rtol=0, atol=1e-6)
    radial = np.sum(delta*track.speed_vector(emission), axis=1)/distance
    assert_allclose(factor, 343./(343.+radial), rtol=1e-12)
    # One time alone gives the same root, without an array around it.
    alone = track.acoustic(RECEIVE, observer)
    assert all(value.shape == () for value in alone)
    assert_allclose(alone[1], emission[2], rtol=0, atol=2e-7)


def test_times_outside_the_track_stay_unsupported():
    track = curved_track()
    observer, _ = observer_and_equation(track)
    factor, emission, distance = track.acoustic(np.array([RECEIVE, 1e3]), observer)
    assert_array_equal(np.isfinite([factor, emission, distance]), [[True, False]]*3)


def test_an_observer_on_the_track_is_still_refused():
    still = Track("still", [0., 1., 2.], [40.]*3, [-100.]*3, [100.]*3, velocity=np.zeros((3, 3)))
    with np.errstate(invalid="ignore"), pytest.raises(AcousticSupportError, match="emission_solver_not_converged"):
        still.acoustic(np.array([1.]), still.xyz[0])
