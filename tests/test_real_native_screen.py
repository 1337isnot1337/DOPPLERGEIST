"""Native dual-bound regressions on saved recorded ridges and ADS-B factors."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from dopplergeist import acoustic_screen as screen, native_screen
from dopplergeist.matching import RidgeTimes, _cache_ridge_fits, _frequency_scale


@unittest.skipIf(native_screen._native is None, "optional native screen is not built")
class NativeScreenRecordedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.recorded = json.loads((Path(__file__).parent / "data" /
                                   "real-ridge-batch-arithmetic.json").read_text())
        cls.arrays = [np.asarray(cls.recorded[key], dtype=np.float64)
                      for key in ("times", "ridge", "weight", "factors", "emissions")]
        cls.event = cls.recorded["event"]
        cls.settings = (_frequency_scale(cls.event),
                        cls.event["quality"].get("source_drift_fraction", .02),
                        cls.event["f0_range_hz"][1])

    def assert_same_evidence(self, actual, expected):
        self.assertEqual(actual is None, expected is None)
        if expected is not None:
            for observed, reference in zip(actual, expected):
                np.testing.assert_array_equal(observed, reference)

    def test_recorded_batches_and_singletons_match_reference_exactly(self):
        # Every subsample is an unchanged observed ridge sample and its saved
        # physical propagation result, not a generated signal or trajectory.
        for samples in (10, 11, 16, 23, 30, 31):
            for first, stop in ((0, 1), (1, 2), (3, 4), (0, 2), (1, 4), (0, 4)):
                arrays = [a[:samples].copy() for a in self.arrays[:3]]
                arrays.extend(a[first:stop, :samples].copy() for a in self.arrays[3:])
                with self.subTest(samples=samples, rows=(first, stop)):
                    actual = native_screen.try_loss_lower_bounds(*arrays, *self.settings)
                    self.assertIsNotNone(actual)
                    self.assert_same_evidence(actual, screen._loss_lower_bounds_numpy(
                        *arrays, *self.settings))

    def test_incomplete_rows_keep_the_reference_active_set(self):
        for kept in ((0,), (1, 3), ()):
            arrays = deepcopy(self.arrays)
            for index in set(range(4)) - set(kept):
                arrays[3][index, 0] = np.nan
            with self.subTest(kept=kept):
                native = native_screen.try_loss_lower_bounds(*arrays, *self.settings)
                if native is not None:
                    for value in native:
                        self.assertEqual(len(value.base), value.nbytes)
                self.assert_same_evidence(screen._loss_lower_bounds(*arrays, *self.settings),
                                          screen._loss_lower_bounds_numpy(*arrays, *self.settings))

    def test_public_rejection_and_ceiling_decisions_are_unchanged(self):
        times, ridge, weight, factors, emissions = self.arrays
        measurement = (RidgeTimes(times), ridge, weight, None)
        lower = screen._loss_lower_bounds_numpy(*self.arrays, *self.settings)[2]
        for group in (1, 3, 16):
            boundaries = group - np.sqrt(lower) / (3 * self.settings[0])
            floors = [0., group - 1., group - .3, float(group), float("nan")]
            floors.extend(float(np.nextafter(boundary, direction))
                          for boundary in boundaries for direction in (-np.inf, np.inf))
            for floor in floors:
                settings = {"score_floor": floor, "group_count": group}
                actual = screen.ridge_trial_rejections(measurement, self.event, factors,
                                                       emissions, **settings)
                with patch.object(native_screen, "_native", None):
                    expected = screen.ridge_trial_rejections(measurement, self.event, factors,
                                                             emissions, **settings)
                self.assert_same_evidence(actual, expected)
        self.assertTrue(np.any(np.isfinite(screen.ridge_trial_rejections(
            measurement, self.event, factors, emissions, score_floor=.7, group_count=1)[1])))

    def test_unsupported_layout_time_order_and_numerics_fall_back(self):
        cases = []
        for index in (3, 4):
            arrays = deepcopy(self.arrays)
            arrays[index] = np.asfortranarray(arrays[index])
            cases.append(arrays)
        cases.append([a.astype(np.float32) for a in self.arrays])
        arrays = deepcopy(self.arrays)
        arrays[0][[0, 1]] = arrays[0][[1, 0]]
        cases.append(arrays)
        arrays = deepcopy(self.arrays)
        arrays[2] *= 1e-200
        cases.append(arrays)
        arrays = deepcopy(self.arrays)
        arrays[4][0] = arrays[4][0, 0]
        cases.append(arrays)
        for index, arrays in enumerate(cases):
            with self.subTest(case=index):
                self.assertIsNone(native_screen.try_loss_lower_bounds(*arrays, *self.settings))
                self.assert_same_evidence(screen._loss_lower_bounds(*arrays, *self.settings),
                                          screen._loss_lower_bounds_numpy(*arrays, *self.settings))

    def test_underflow_policy_uses_reference_and_preserves_exception(self):
        arrays = deepcopy(self.arrays)
        arrays[2] *= 1e-200
        with np.errstate(under="raise"):
            self.assertIsNone(native_screen.try_loss_lower_bounds(*arrays, *self.settings))
            with self.assertRaises(FloatingPointError):
                screen._loss_lower_bounds(*arrays, *self.settings)

    def test_cache_rechecks_changed_native_backend(self):
        times, ridge, weight, factors, emissions = self.arrays
        measurement = (RidgeTimes(times), ridge, weight, None)

        @_cache_ridge_fits
        def run():
            actual = screen.ridge_trial_rejections(measurement, self.event, factors, emissions,
                                                   score_floor=.7, group_count=1)
            with patch.object(native_screen, "_native", None), patch.object(
                    screen, "_loss_lower_bounds_numpy", wraps=screen._loss_lower_bounds_numpy) as reference:
                expected = screen.ridge_trial_rejections(measurement, self.event, factors, emissions,
                                                         score_floor=.7, group_count=1)
                self.assertEqual(reference.call_count, 1)
            self.assert_same_evidence(actual, expected)

        run()


if __name__ == "__main__":
    unittest.main()
