"""Exact live metadata checks on prepared inputs from the recorded workload."""
from copy import deepcopy
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import numpy as np

from dopplergeist import matching, scoring_inputs as inputs


@unittest.skipUnless(callable(getattr(inputs._native_inputs, "prepared_current", None)),
                     "optional native prepared-input check is not built")
class RecordedPreparedCurrentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workload = json.loads((Path(__file__).parent / "data" / "real-search-workloads.json").read_text())
        cls.dispatch = inputs._PreparedScoreInput.current
        cls.reference = inputs._PreparedScoreInput.current.__wrapped__

    def prepared(self):
        @matching._cache_ridge_fits
        def make():
            events, measurements = matching.prepare_events(deepcopy(self.workload["events"]))
            events, measurements = matching._prepare_score_inputs(events, measurements)
            tokens = matching._prepared_score_tokens(measurements, events)
            self.assertIsNotNone(tokens)
            self.assertEqual(len(tokens), 16)
            cache = matching._ridge_fit_cache.get()
            self.assertLessEqual(cache.score_input_bytes, cache.score_input_limit)
            return list(zip(tokens, measurements, events))
        return make()

    def native(self, token, measurement, event):
        return inputs._native_inputs.prepared_current(
            token, measurement, event, inputs._PreparedScoreInput,
            np.ndarray, inputs._SETTING_KEYS, inputs._MISSING)

    def compare(self, token, measurement, event):
        outcomes = []
        for function in (type(self).reference, type(self).dispatch):
            try:
                result = function(token, measurement, event)
                outcomes.append((type(result), result))
            except Exception as error:
                outcomes.append((type(error), str(error)))
        self.assertEqual(outcomes[1], outcomes[0])
        return outcomes[0]

    def test_all_sixteen_recorded_snapshots_enter_native_without_added_metadata(self):
        for index, (token, measurement, event) in enumerate(self.prepared()):
            with self.subTest(event=index):
                fields_before = {key: id(value) for key, value in vars(token).items()}
                self.assertIs(self.native(token, measurement, event), True)
                self.assertEqual(self.compare(token, measurement, event), (bool, True))
                self.assertEqual({key: id(value) for key, value in vars(token).items()}, fields_before)

    def test_identity_settings_and_array_metadata_mutations_keep_reference_bools(self):
        changes = ("event_identity", "measurement_identity", "quality_identity", "bounds_identity",
                   "equal_bound_object", "equal_setting_object", "time_identity", "shape", "dtype",
                   "strides", "writable", "base", "bounds_length", "missing_saved_shapes")
        for change in changes:
            with self.subTest(change=change):
                token, measurement, event = self.prepared()[0]
                if change == "event_identity":
                    event = dict(event)
                elif change == "measurement_identity":
                    measurement = tuple(item for item in measurement)
                elif change == "quality_identity":
                    event["quality"] = dict(event["quality"])
                elif change == "bounds_identity":
                    event["f0_range_hz"] = list(event["f0_range_hz"])
                elif change == "equal_bound_object":
                    original = event["f0_range_hz"][0]
                    event["f0_range_hz"][0] = float.fromhex(original.hex())
                    self.assertIsNot(event["f0_range_hz"][0], original)
                elif change == "equal_setting_object":
                    key = next(key for key in inputs._SETTING_KEYS if type(event["quality"].get(key)) is float)
                    original = event["quality"][key]
                    event["quality"][key] = float.fromhex(original.hex())
                    self.assertIsNot(event["quality"][key], original)
                elif change == "time_identity":
                    measurement[0].time = measurement[0].time.copy()
                elif change == "shape":
                    token.arrays[1].shape = (1, -1)
                elif change == "dtype":
                    token.arrays[1].dtype = np.int64
                elif change == "strides":
                    token.arrays[1].strides = (0,)
                elif change in ("writable", "base"):
                    copied = token.arrays[1].copy()
                    token.arrays = (token.arrays[0], copied, token.arrays[2])
                    if change == "writable":
                        token.bases = tuple(array.base for array in token.arrays)
                    else:
                        copied.setflags(write=False)
                elif change == "bounds_length":
                    event["f0_range_hz"].append(event["f0_range_hz"][0])
                else:
                    del token.shapes
                kind, result = self.compare(token, measurement, event)
                if change == "missing_saved_shapes":
                    self.assertIs(kind, AttributeError)
                else:
                    self.assertIs(kind, bool)
                    self.assertIs(result, False)

    def test_private_metadata_variants_do_not_add_identity_requirements(self):
        token, measurement, event = self.prepared()[0]
        copied = token.arrays[1].copy()
        copied.setflags(write=False)
        token.arrays = (token.arrays[0], copied, token.arrays[2])
        token.bases = tuple(array.base for array in token.arrays)
        self.assertIsNot(measurement[1], token.arrays[1])
        self.assertEqual(self.compare(token, measurement, event), (bool, True))
        # The original zip behavior is authoritative for unusual private tuples.
        token.bound_values = token.bound_values[:1]
        self.assertIsNone(self.native(token, measurement, event))
        self.assertEqual(self.compare(token, measurement, event), (bool, True))
        token.shapes = token.shapes[:2]
        self.assertIsNone(self.native(token, measurement, event))
        self.assertEqual(self.compare(token, measurement, event), (bool, True))

    def test_repeated_calls_revalidate_mutation_and_restoration(self):
        token, measurement, event = self.prepared()[0]
        original = event["f0_range_hz"][0]
        self.assertEqual(self.compare(token, measurement, event), (bool, True))
        event["f0_range_hz"][0] = float(np.nextafter(original, np.inf))
        self.assertEqual(self.compare(token, measurement, event), (bool, False))
        event["f0_range_hz"][0] = original
        self.assertEqual(self.compare(token, measurement, event), (bool, True))

    def test_singleton_empty_and_noncanonical_saved_layouts_use_python(self):
        for samples in (0, 1):
            token, measurement, event = self.prepared()[0]
            arrays = tuple(array[:samples] for array in token.arrays)
            measurement[0].time = arrays[0]
            token.arrays = arrays
            token.shapes = tuple(array.shape for array in arrays)
            token.strides = tuple(array.strides for array in arrays)
            token.bases = tuple(array.base for array in arrays)
            self.assertIsNone(self.native(token, measurement, event))
            self.assertEqual(self.compare(token, measurement, event), (bool, True))
            if samples == 1:
                arrays[0].strides = (-8,)
                self.assertIsNone(self.native(token, measurement, event))
                self.assertEqual(self.compare(token, measurement, event), (bool, False))

    def test_custom_array_and_dictionary_hooks_are_left_to_python(self):
        calls = []
        class CustomArray(np.ndarray):
            @property
            def dtype(self):
                calls.append("dtype")
                return np.ndarray.dtype.__get__(self)
        token, measurement, event = self.prepared()[0]
        custom = token.arrays[1].view(CustomArray)
        token.arrays = (token.arrays[0], custom, token.arrays[2])
        token.bases = tuple(array.base for array in token.arrays)
        self.assertIsNone(self.native(token, measurement, event))
        self.assertEqual(calls, [])
        expected = type(self).reference(token, measurement, event)
        expected_calls = list(calls)
        calls.clear()
        self.assertEqual(type(self).dispatch(token, measurement, event), expected)
        self.assertEqual(calls, expected_calls)
        class CustomQuality(dict):
            def get(self, key, default=None):
                calls.append(key)
                return super().get(key, default)
        token, measurement, event = self.prepared()[0]
        event["quality"] = token.quality = CustomQuality(event["quality"])
        calls.clear()
        self.assertIsNone(self.native(token, measurement, event))
        self.assertEqual(calls, [])
        expected = type(self).reference(token, measurement, event)
        expected_calls = list(calls)
        calls.clear()
        self.assertEqual(type(self).dispatch(token, measurement, event), expected)
        self.assertEqual(calls, expected_calls)

    def test_class_descriptors_and_attribute_hooks_are_not_bypassed(self):
        for change in ("prepared_descriptor", "spec_descriptor", "attribute_hook"):
            token, measurement, event = self.prepared()[0]
            calls = []
            if change == "prepared_descriptor":
                def value(owner):
                    calls.append("quality")
                    return vars(owner)["quality"]
                context = patch.object(inputs._PreparedScoreInput, "quality", property(value), create=True)
            elif change == "spec_descriptor":
                def value(owner):
                    calls.append("time")
                    return vars(owner)["time"]
                context = patch.object(matching.RidgeTimes, "time", property(value), create=True)
            else:
                def value(owner, name):
                    calls.append(name)
                    return object.__getattribute__(owner, name)
                context = patch.object(inputs._PreparedScoreInput, "__getattribute__", value)
            with self.subTest(change=change), context:
                self.assertIsNone(self.native(token, measurement, event))
                self.assertEqual(calls, [])
                expected = type(self).reference(token, measurement, event)
                expected_calls = list(calls)
                calls.clear()
                self.assertEqual(type(self).dispatch(token, measurement, event), expected)
                self.assertEqual(calls, expected_calls)

    def test_changed_native_provider_and_type_policy_use_original_checks(self):
        token, measurement, event = self.prepared()[0]
        event["f0_range_hz"][0] = float(np.nextafter(event["f0_range_hz"][0], np.inf))
        def changed(*args):
            raise AssertionError("Changed native provider must not run")
        with patch.object(inputs._native_inputs, "prepared_current", changed):
            self.assertEqual(self.compare(token, measurement, event), (bool, False))
        with patch.object(inputs, "_native_inputs", object()):
            self.assertEqual(self.compare(token, measurement, event), (bool, False))
        calls = []
        def missing(name):
            calls.append(name)
            raise AttributeError(name)
        with patch.object(inputs._native_inputs, "__getattr__", missing, create=True):
            with patch.object(inputs._native_inputs, "prepared_current", create=True):
                del inputs._native_inputs.prepared_current
                self.assertEqual(self.compare(token, measurement, event), (bool, False))
            self.assertEqual(calls, [])
        with patch.object(matching, "__getattr__", missing, create=True):
            with patch.object(matching, "RidgeTimes", create=True):
                del matching.RidgeTimes
                self.assertEqual(self.compare(token, measurement, event), (bool, False))
            self.assertEqual(calls, [])
        with patch.object(np, "__getattr__", missing):
            with patch.object(np, "ndarray", create=True):
                del np.ndarray
                self.assertEqual(self.compare(token, measurement, event), (bool, False))
            self.assertEqual(calls, [])
        token, measurement, event = self.prepared()[0]
        with patch.object(inputs, "_FLOAT64", np.dtype("int64")):
            self.assertEqual(self.compare(token, measurement, event), (bool, False))
        class CustomPrepared(inputs._PreparedScoreInput):
            pass
        custom = object.__new__(CustomPrepared)
        vars(custom).update(vars(token))
        self.assertIsNone(self.native(custom, measurement, event))
        self.assertEqual(self.compare(custom, measurement, event), (bool, True))


if __name__ == "__main__":
    unittest.main()
