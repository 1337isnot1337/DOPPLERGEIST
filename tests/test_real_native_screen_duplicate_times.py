"""Exact screening of a recorded harmonic group with repeated receive times.

All 222 samples come from the prepared event-0011 group in the bundled audio
workload. Geometry uses the complete a46d03:38 trajectory, recorded receiver,
and the full CPA-proposed clock grid. Repeated columns remain in propagation,
the emission span, and the weight sum; only dual sample selection is unique.
"""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from dopplergeist import acoustic_screen as screen, geometry, matching, native_acoustic, native_screen, search
from dopplergeist.geometry import Track, ecef


@unittest.skipIf(native_screen._native is None, "optional native screen is not built")
class RecordedDuplicateTimeScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = Path(__file__).parent / "data"
        workload = json.loads((directory / "real-search-workloads.json").read_text())
        cases = json.loads((directory / "real-cpa-clock-tracks.json").read_text())["cases"]
        data = next(case["track"] for case in cases if case["track"]["id"] == "a46d03:38")
        track = Track(data["id"], *(np.asarray(data[key], dtype=float)
                      for key in ("time", "lat", "lon", "altitude")),
                      data["typecode"], None if data["velocity"] is None
                      else np.asarray(data["velocity"], dtype=float))
        track.altitude_basis = deepcopy(data["altitude_basis"])
        point = workload["cases"]["previous-fit"]["point"]
        observer = ecef(point["lat"], point["lon"], point["elev_m"])
        cls.track, cls.observer = track, observer
        events, measurements = matching.prepare_events(workload["events"])
        events, measurements = matching._prepare_score_inputs(events, measurements)
        cls.event, cls.measurement = events[10], measurements[10]
        times, ridge, weight = (np.asarray(value, dtype=np.float64)
                               for value in (cls.measurement[0].time,
                                             cls.measurement[1], cls.measurement[2]))
        if cls.event["event_id"] != "event-0011" or len(times) != 222:
            raise AssertionError("The recorded duplicate-time group changed")
        prepared = search._PreparedCPATrack(track, 343.0, 2.0)
        rows = search._ordered_cpa_rows(prepared.raw_rows(
            np.asarray([observer]), np.asarray([point["point_id"]], dtype=np.int64), 20000.0), 2.0)
        table = pd.DataFrame(rows, columns=search._CPA_COLUMNS)
        candidates, _ = matching.association_candidates(table, [cls.event])
        # The second actual CPA has complete support across the full clock grid.
        candidate = max(candidates, key=lambda row: row["passes"][0]["emission_time"])
        anchor = candidate["passes"][0]["receive_time"] - cls.event["cpa_receive_s"]
        lo, hi = candidate["recording_start_bounds_s"]
        sweep = workload["scoring"]["time_sweep_s"]
        step = workload["scoring"]["time_step_s"]
        lo, hi = lo - sweep, hi + sweep
        shifts = np.linspace(lo - anchor, hi - anchor,
                             max(1, int(np.ceil((hi - lo) / step))) + 1)
        cls.starts = np.asarray([anchor + float(shift) for shift in shifts])
        unique, inverse = np.unique(cls.starts[:, None] + times[None, :], return_inverse=True)
        factors, emissions, _ = track.acoustic(unique, observer, 343.0)
        shape = (len(cls.starts), len(times))
        cls.arrays = [times, ridge, weight, factors[inverse].reshape(shape),
                      emissions[inverse].reshape(shape)]
        cls.settings = (matching._frequency_scale(cls.event),
                        cls.event["quality"].get("source_drift_fraction", .02),
                        cls.event["f0_range_hz"][1])

    @unittest.skipIf(native_acoustic._native is None, "optional acoustic extension is not built")
    def test_grid_matches_python_solver_including_partial_vector_blocks(self):
        native, track, observer = native_acoustic._native, self.track, self.observer
        times = np.ascontiguousarray(self.arrays[0])
        start, end = track.time[0], track.time[-1]
        first = start + np.linalg.norm(track.xyz[0] - observer) / 343.
        last = end + np.linalg.norm(track.xyz[-1] - observer) / 343.
        packed = geometry._packed_kinematics(track.spline, track.derivative)
        before = native.successful_grid_calls()
        for rows in (2, 3, 4, 5, len(self.starts) - 1, len(self.starts)):
            with self.subTest(rows=rows):
                starts = self.starts[:rows]
                receive = starts[:, None] + times[None, :]
                with patch.object(native_acoustic, "_native", None):
                    expected = track.acoustic(receive, observer, 343.)
                args = (starts, times, observer, track.spline.c, packed.c, packed.x,
                        track.origin, start, end, 343., first, last)
                factors, emissions = np.empty_like(receive), np.empty_like(receive)
                self.assertTrue(native.solve_grid(*args, factors, emissions))
                self.assertEqual(factors.tobytes(), expected[0].tobytes())
                self.assertEqual(emissions.tobytes(), expected[1].tobytes())
                self.assertFalse(native.solve_grid(*args, factors, factors))
                self.assertFalse(native.solve_grid(*args, factors, emissions.ravel()))
        self.assertEqual(native.successful_grid_calls() - before, 6)

    @unittest.skipIf(native_acoustic._native is None, "optional acoustic extension is not built")
    def test_optional_cuda_worker_matches_recorded_propagation_after_startup_checks(self):
        from dopplergeist import gpu_acoustic

        times, _, _, factors, emissions = self.arrays
        with gpu_acoustic.accelerator(1) as slots:
            if not slots:
                self.skipTest("requires compiled PTX and a CUDA device")
            client = gpu_acoustic._Client(slots[0])
            with patch.object(native_acoustic, "_gpu_client", client):
                # This track needs interval-specific motion checks. The shortcut
                # that requires a whole-track speed bound must defer to Track.
                self.assertIsNone(native_acoustic.try_clock_grid(
                    self.track, self.observer, self.starts[:64], times, 343.))
                # Three startup comparisons followed by an unaided GPU result.
                for rows in (64, 65, 66, 67):
                    receive = self.starts[:rows, None] + times[None, :]
                    result = self.track.acoustic(receive.ravel(), self.observer, 343.)
                    self.assertEqual(result[0].tobytes(), factors[:rows].tobytes())
                    self.assertEqual(result[1].tobytes(), emissions[:rows].tobytes())
                self.assertEqual(client.grid_calls, 0)
                self.assertEqual(client.calls, 4)

    def assert_evidence_exact(self, actual, expected):
        self.assertEqual(actual is None, expected is None)
        if expected is not None:
            for observed, reference in zip(actual, expected):
                np.testing.assert_array_equal(observed, reference)
                self.assertEqual(observed.dtype, reference.dtype)
                self.assertEqual(observed.tobytes(), reference.tobytes())

    def test_complete_222_column_batch_matches_first_occurrence_reference(self):
        times, ridge, weight, factors, emissions = self.arrays
        _, first = np.unique(times, return_index=True)
        self.assertEqual(len(first), 142)
        self.assertEqual(np.count_nonzero(np.diff(times) == 0), 80)
        self.assertTrue(np.all(np.diff(times) >= 0))
        self.assertEqual(factors.shape, (188, 222))
        self.assertTrue(np.isfinite(factors).all() and np.isfinite(emissions).all())
        self.assertTrue(np.all(weight > 0))
        selected = first[np.linspace(0, len(first) - 1, 48, dtype=int)]
        self.assertEqual(len(selected), 48)
        self.assertGreater(np.sum(weight), np.sum(weight[selected]))
        actual = native_screen.try_loss_lower_bounds(*self.arrays, *self.settings)
        self.assertIsNotNone(actual)
        self.assert_evidence_exact(actual, screen._loss_lower_bounds_numpy(*self.arrays, *self.settings))
        self.assertEqual(len(actual[0]), len(self.starts))
        self.assertTrue(np.any(actual[2] > 0))

    def test_singletons_and_distinct_sample_cap_use_exact_reduction_order(self):
        _, first = np.unique(self.arrays[0], return_index=True)
        # Prefixes retain unchanged observed samples, including their repeats.
        for stop in (int(first[9]) + 1, int(first[47]) + 1,
                     int(first[48]) + 1, len(self.arrays[0])):
            for rows in (slice(0, 1), slice(93, 94), slice(0, 3), slice(None)):
                arrays = [value[:stop].copy() for value in self.arrays[:3]]
                arrays.extend(value[rows, :stop].copy() for value in self.arrays[3:])
                with self.subTest(samples=stop, rows=rows):
                    actual = native_screen.try_loss_lower_bounds(*arrays, *self.settings)
                    self.assertIsNotNone(actual)
                    self.assert_evidence_exact(actual, screen._loss_lower_bounds_numpy(*arrays, *self.settings))

    def test_unordered_columns_and_fewer_than_three_distinct_times_fall_back(self):
        permutation = np.arange(len(self.arrays[0]))[::-1]
        arrays = [value[permutation].copy() for value in self.arrays[:3]]
        arrays.extend(value[:, permutation].copy() for value in self.arrays[3:])
        self.assertIsNone(native_screen.try_loss_lower_bounds(*arrays, *self.settings))
        self.assert_evidence_exact(screen._loss_lower_bounds(*arrays, *self.settings),
                                   screen._loss_lower_bounds_numpy(*arrays, *self.settings))
        _, first = np.unique(self.arrays[0], return_index=True)
        stop = int(first[2])
        arrays = [value[:stop].copy() for value in self.arrays[:3]]
        arrays.extend(value[:, :stop].copy() for value in self.arrays[3:])
        self.assertLess(len(np.unique(arrays[0])), 3)
        self.assertIsNone(native_screen.try_loss_lower_bounds(*arrays, *self.settings))
        self.assertIsNone(screen._loss_lower_bounds_numpy(*arrays, *self.settings))

    def test_public_rejections_and_near_boundary_ceilings_remain_exact(self):
        factors, emissions = self.arrays[3:]
        lower = screen._loss_lower_bounds_numpy(*self.arrays, *self.settings)[2]
        ceilings = 1.0 - np.sqrt(lower) / (3.0 * self.settings[0])
        floors = [0.0, 0.7, 1.0]
        floors.extend(float(np.nextafter(ceilings[index], direction))
                      for index in (0, len(ceilings) // 2, len(ceilings) - 1)
                      for direction in (-np.inf, np.inf))
        for floor in floors:
            with self.subTest(score_floor=floor):
                actual = screen.ridge_trial_rejections(
                    self.measurement, self.event, factors, emissions, score_floor=floor, group_count=1)
                with patch.object(native_screen, "_native", None):
                    expected = screen.ridge_trial_rejections(
                        self.measurement, self.event, factors, emissions, score_floor=floor, group_count=1)
                self.assert_evidence_exact(actual, expected)


if __name__ == "__main__":
    unittest.main()
