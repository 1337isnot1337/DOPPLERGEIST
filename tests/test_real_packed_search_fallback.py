"""Replay a packed attempt's complete recorded batch after support failure.

The five starts are software clock hypotheses. Aircraft observations and the
31 measured ridge samples are unchanged. Removing the middle clock hides a
whole-batch motion-support failure; fallback must not retry that full batch.
"""
from copy import deepcopy
import json
import math
from pathlib import Path
import unittest

import numpy as np

from dopplergeist import matching, native_acoustic, native_ridge_batch, native_trials, search, trial_prefix
from dopplergeist.geometry import AcousticSupportError, Track, ecef


STARTS = (1788904859.229664, 1788904919.229664, 1788905039.229664,
          1788905159.229664, 1788905219.229664)
SUPPORTED_SUBSET = (0, 1, 3, 4)


def normalized(value):
    """Keep exact finite values and error fields; compare NaNs by kind."""
    if isinstance(value, BaseException):
        return {"error_type": type(value).__name__, "message": str(value),
                "attributes": normalized(vars(value))}
    if isinstance(value, dict):
        return {key: normalized(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalized(item) for item in value]
    if isinstance(value, np.ndarray):
        return {"dtype": value.dtype.str, "shape": list(value.shape),
                "values": normalized(value.tolist())}
    if isinstance(value, np.generic):
        return normalized(value.item())
    if isinstance(value, float):
        if math.isnan(value):
            return {"float": "nan"}
        if math.isinf(value):
            return {"float": "+inf" if value > 0 else "-inf"}
        return {"float_hex": value.hex()}
    return value


@unittest.skipUnless(
    native_trials.canonical_backend() and native_ridge_batch.canonical_backend()
    and native_acoustic._native is not None,
    "native packed trials, ridge batches, and acoustic propagation are required",
)
class RecordedPackedSearchFallbackTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = Path(__file__).parent / "data"
        cases = json.loads((directory / "real-cpa-clock-tracks.json").read_text())["cases"]
        cls.case = cases[6]
        if cls.case["track"]["id"] != "ad340b:8":
            raise AssertionError("The recorded full-batch counterexample changed")
        cls.ridge = json.loads((directory / "real-ridge-batch-arithmetic.json").read_text())
        if len(cls.ridge["times"]) != 31:
            raise AssertionError("The complete recorded ridge fixture changed")

    def track(self):
        data = self.case["track"]
        track = Track(data["id"], *(np.asarray(data[key], dtype=float)
                      for key in ("time", "lat", "lon", "altitude")),
                      data["typecode"], None if data["velocity"] is None
                      else np.asarray(data["velocity"], dtype=float))
        track.altitude_basis = deepcopy(data["altitude_basis"])
        return track

    def observer(self):
        point = self.case["point"]
        return ecef(point["lat"], point["lon"], point["elev_m"])

    def scope(self, use_dual=False):
        measurement = (matching.RidgeTimes(np.asarray(self.ridge["times"], dtype=float)),
                       np.asarray(self.ridge["ridge"], dtype=float),
                       np.asarray(self.ridge["weight"], dtype=float), {})
        events, measurements = matching._prepare_score_inputs(
            [deepcopy(self.ridge["event"])], [measurement])
        tracks, observer = [self.track()], self.observer()
        starts, c, score_floor = np.asarray(STARTS, dtype=float), 343.0, 0.0
        # Keep the same c object in the generator and canonical request.
        batches = matching._iter_acoustic_trials(tracks, measurements, observer, starts, c)
        request = trial_prefix.request(tracks, events, measurements, observer, starts, c,
                                       batches, score_floor, use_dual, False)
        self.assertIsNotNone(request, "The test must enter the canonical packed request")
        arguments = dict(tracks=tracks, events=events, measurements=measurements,
                         observer=observer, starts=starts, c=c, acoustic_batches=batches,
                         score_floor=score_floor, use_dual=use_dual, legacy_first_batch=False)
        return request, arguments

    def test_full_batch_error_cannot_be_removed_with_one_clock(self):
        times = np.asarray(self.ridge["times"], dtype=float)
        starts = np.asarray(STARTS, dtype=float)
        full = np.unique(starts[:, None] + times[None, :])
        with self.assertRaises(AcousticSupportError) as caught:
            self.track().acoustic(full, self.observer(), 343.0)
        self.assertEqual(caught.exception.reason, "non_subsonic_motion")
        self.assertEqual(caught.exception.track_id, "ad340b:8")
        subset = np.unique(starts[list(SUPPORTED_SUBSET), None] + times[None, :])
        self.assertLess(len(subset), len(full))
        values = self.track().acoustic(subset, self.observer(), 343.0)
        for value in values:
            self.assertEqual(value.shape, subset.shape)
            self.assertTrue(np.isfinite(value).all())

    def test_packed_attempt_replays_consumed_failed_full_batch(self):
        @matching._cache_ridge_fits
        def reference_batch():
            _, arguments = self.scope()
            before = native_acoustic._native.successful_calls()
            batches = list(arguments["acoustic_batches"])
            return batches, native_acoustic._native.successful_calls() - before

        @matching._cache_ridge_fits
        def run():
            request, arguments = self.scope()
            native_before = native_acoustic._native.successful_calls()
            result = native_trials.try_batched_trial_summary(**arguments, reusable=request)
            self.assertIsInstance(result, native_trials.TrialFallback)
            native_after = native_acoustic._native.successful_calls()
            self.assertEqual(list(result.replay_batches), [None])
            self.assertEqual(native_acoustic._native.successful_calls(), native_after)
            return native_after - native_before

        reference, reference_calls = reference_batch()
        native_calls = run()
        self.assertEqual(reference, [None])
        self.assertEqual(native_calls, reference_calls)

    def test_search_fallback_keeps_outcomes_errors_and_propagation(self):
        @matching._cache_ridge_fits
        def run(packed, use_dual):
            _, arguments = self.scope(use_dual)
            before = native_acoustic._native.successful_calls()
            result = search._batched_ridge_trials(**arguments, packed=packed)
            return result, native_acoustic._native.successful_calls() - before

        for use_dual in (False, True):
            with self.subTest(use_dual=use_dual):
                # Separate scopes prevent prefix/cache hits from hiding an arm.
                reference, reference_calls = run(False, use_dual)
                actual, actual_calls = run(True, use_dual)
                self.assertEqual(normalized(actual), normalized(reference))
                self.assertEqual(actual_calls, reference_calls)
                self.assertGreater(reference_calls, 0)
                outcomes = actual[0]
                self.assertIsInstance(outcomes, list)
                self.assertEqual(len(outcomes), len(STARTS))
                errors = [row[2] for row in outcomes]
                self.assertIsInstance(errors[2], AcousticSupportError)
                self.assertEqual(errors[2].reason, "non_subsonic_motion")
                self.assertTrue(all(errors[index] is None for index in SUPPORTED_SUBSET))


if __name__ == "__main__":
    unittest.main()
