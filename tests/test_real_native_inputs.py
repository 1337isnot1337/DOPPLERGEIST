"""Native metadata snapshots retain the recorded events and Python semantics."""
import cProfile
from copy import deepcopy
import json
from pathlib import Path
import struct
import sys
import unittest
from unittest.mock import patch

import numpy as np

from dopplergeist import matching, scoring_inputs as inputs


@unittest.skipIf(inputs._native_inputs is None, "optional native input copier is not built")
class RecordedNativeInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        workload = json.loads((Path(__file__).parent / "data" / "real-search-workloads.json").read_text())
        events, cls.measurements = matching.prepare_events(workload["events"])
        cls.events = list(events)
        if len(cls.events) != 16:
            raise AssertionError("The recorded prepared event inventory changed")
        cls.budget = 32 * 1024 * 1024

    def assert_exact(self, actual, expected):
        self.assertIs(type(actual), type(expected))
        if type(expected) is dict:
            self.assertEqual(list(actual), list(expected))
            for key in expected:
                self.assert_exact(actual[key], expected[key])
        elif type(expected) in (list, tuple):
            self.assertEqual(len(actual), len(expected))
            for observed, reference in zip(actual, expected):
                self.assert_exact(observed, reference)
        elif type(expected) is float:
            self.assertEqual(struct.pack("=d", actual), struct.pack("=d", expected))
        elif type(expected) is np.float64:
            self.assertEqual(actual.tobytes(), expected.tobytes())
            self.assertIs(actual, expected)
        else:
            self.assertEqual(actual, expected)

    def copy_outcome(self, function, value, budget):
        remaining = [budget]
        try:
            copied = function(value, remaining)
        except (TypeError, RecursionError) as error:
            return None, remaining[0], (type(error), str(error))
        return copied, remaining[0], None

    def assert_same_outcome(self, value, budget):
        expected, expected_remaining, expected_error = self.copy_outcome(inputs._plain_copy, value, budget)
        actual, actual_remaining, actual_error = self.copy_outcome(inputs._snapshot_plain, value, budget)
        self.assertEqual(actual_error, expected_error)
        self.assertEqual(actual_remaining, expected_remaining)
        self.assert_exact(actual, expected)
        return actual, actual_remaining, actual_error

    def assert_detached_containers(self, actual, original):
        if type(original) is dict:
            self.assertIsNot(actual, original)
            for key in original:
                self.assert_detached_containers(actual[key], original[key])
        elif type(original) in (list, tuple):
            if type(original) is list or original:
                self.assertIsNot(actual, original)
            for observed, source in zip(actual, original):
                self.assert_detached_containers(observed, source)

    def native_profile(self, value, budget):
        # Observe the real C entry without replacing any copy or numeric function.
        profiler = cProfile.Profile()
        remaining = [budget]
        result = profiler.runcall(inputs._snapshot_plain, value, remaining)
        calls = sum(entry.callcount for entry in profiler.getstats()
                    if isinstance(entry.code, str) and "_native_inputs.copy_plain" in entry.code)
        return result, remaining[0], calls

    def test_all_recorded_events_keep_exact_types_bits_order_and_byte_charge(self):
        for index, value in enumerate([*self.events, self.events]):
            with self.subTest(event=index):
                expected_remaining = [self.budget]
                expected = inputs._plain_copy(value, expected_remaining)
                native = inputs._NATIVE_COPY(value, self.budget, np.float64, sys.getsizeof)
                self.assertIsNotNone(native)
                actual, remaining = native
                self.assert_exact(actual, expected)
                self.assertEqual(remaining, expected_remaining[0])
                self.assert_detached_containers(actual, value)
                self.assert_same_outcome(value, self.budget)
        _, _, calls = self.native_profile(self.events, self.budget)
        self.assertEqual(calls, 1, "The ordinary recorded inputs must enter the native copier")

    def test_snapshots_are_isolated_from_source_and_each_other(self):
        source = deepcopy(self.events)
        original = inputs._plain_copy(source, [self.budget])
        first = inputs._snapshot_plain(source, [self.budget])
        second = inputs._snapshot_plain(source, [self.budget])
        self.assert_detached_containers(first, source)
        self.assert_detached_containers(first, second)
        source[0]["quality"]["cpa_tolerance_s"] += 1.0
        source[0]["ridge"][0]["weight"] += 1.0
        source.append(source[0])
        self.assert_exact(first, original)
        self.assert_exact(second, original)
        first[1]["quality"]["cpa_tolerance_s"] += 1.0
        self.assert_exact(second, original)

    def test_insufficient_budgets_replay_exact_python_failure_and_remaining_bytes(self):
        remaining = [self.budget]
        inputs._plain_copy(self.events, remaining)
        charge = self.budget - remaining[0]
        for budget in (0, sys.getsizeof(self.events) - 1, sys.getsizeof(self.events),
                       charge - 1, charge, charge + 1):
            with self.subTest(budget=budget):
                native = inputs._NATIVE_COPY(self.events, budget, np.float64, sys.getsizeof)
                actual, after, error = self.assert_same_outcome(self.events, budget)
                if budget < charge:
                    self.assertIsNone(native)
                    self.assertIsNone(actual)
                    self.assertIn("budget exceeded", error[1])
                    self.assertLess(after, 0)
                else:
                    self.assertIsNotNone(native)
                    self.assertIsNone(error)
                    self.assertEqual(after, budget - charge)

    def test_custom_values_and_keys_are_rejected_without_copy_or_size_hooks(self):
        calls = []
        class Hooks:
            def __copy__(self):
                calls.append("copy")
                raise AssertionError("custom copy hook invoked")
            def __deepcopy__(self, memo):
                calls.append("deepcopy")
                raise AssertionError("custom deepcopy hook invoked")
            def __reduce_ex__(self, protocol):
                calls.append("reduce")
                raise AssertionError("custom reduction hook invoked")
            def __sizeof__(self):
                calls.append("sizeof")
                raise AssertionError("custom size hook invoked")
        class CustomList(Hooks, list):
            def __iter__(self):
                calls.append("iter")
                raise AssertionError("custom iteration hook invoked")
        class CustomKey(str):
            def __sizeof__(self):
                calls.append("key_size")
                raise AssertionError("custom key size hook invoked")
        values = [Hooks(), CustomList([self.events[0]]),
                  {"event": self.events[0], "unsupported": Hooks()},
                  {CustomKey("event"): self.events[0]}]
        for value in values:
            with self.subTest(value_type=type(value).__name__):
                self.assertIsNone(inputs._NATIVE_COPY(value, self.budget, np.float64, sys.getsizeof))
                _, _, error = self.assert_same_outcome(value, self.budget)
                self.assertIn("Custom scoring input", error[1])
                self.assertEqual(calls, [])

    def test_numpy_float64_scalars_keep_identity_and_special_value_bits(self):
        values = tuple(np.float64(value) for value in (0.0, -0.0, float("nan"),
                                                      float("inf"), -float("inf")))
        payload_nan = np.array([0x7FF800000000002A], dtype=np.uint64).view(np.float64)[0]
        values += (payload_nan,)
        copied, _, error = self.assert_same_outcome(values, self.budget)
        self.assertIsNone(error)
        for actual, original in zip(copied, values):
            self.assertIs(actual, original)
            self.assertEqual(actual.tobytes(), original.tobytes())

    def test_changed_python_size_and_native_hooks_keep_reference_behavior(self):
        original_copy, original_sizeof = inputs._plain_copy, sys.getsizeof
        copy_calls, size_calls, native_calls = [], [], []
        def changed_copy(value, remaining):
            copy_calls.append(type(value))
            return original_copy(value, remaining)
        with patch.object(inputs, "_plain_copy", changed_copy):
            actual, remaining, count = self.native_profile(self.events[0], self.budget)
            self.assertGreater(len(copy_calls), 0)
            self.assertEqual(count, 0)
            expected_remaining = [self.budget]
            expected = original_copy(self.events[0], expected_remaining)
            self.assert_exact(actual, expected)
            self.assertEqual(remaining, expected_remaining[0])
        def changed_sizeof(value):
            size_calls.append(type(value))
            return original_sizeof(value) + 1
        with patch.object(sys, "getsizeof", changed_sizeof):
            self.assert_same_outcome(self.events[0], self.budget)
            _, _, count = self.native_profile(self.events[0], self.budget)
            self.assertEqual(count, 0)
            self.assertGreater(len(size_calls), 0)
        def changed_native(*args):
            native_calls.append(args)
            raise AssertionError("changed native entry invoked")
        with patch.object(inputs._native_inputs, "copy_plain", changed_native):
            self.assert_same_outcome(self.events[0], self.budget)
        self.assertEqual(native_calls, [])

    def test_deep_values_and_small_or_changed_recursion_limit_keep_python_path(self):
        value = self.events[0]
        for _ in range(70):
            value = [value]
        self.assertIsNone(inputs._NATIVE_COPY(value, self.budget, np.float64, sys.getsizeof))
        _, _, error = self.assert_same_outcome(value, self.budget)
        self.assertIsNone(error)
        original_limit = sys.getrecursionlimit()
        try:
            sys.setrecursionlimit(256)
            self.assert_same_outcome(self.events[0], self.budget)
            _, _, calls = self.native_profile(self.events[0], self.budget)
            self.assertEqual(calls, 0)
        finally:
            sys.setrecursionlimit(original_limit)
        with patch.object(sys, "getrecursionlimit", lambda: original_limit):
            _, _, calls = self.native_profile(self.events[0], self.budget)
            self.assertEqual(calls, 0)

    def test_direct_c_entry_refuses_custom_size_callbacks_and_numpy_types(self):
        calls = []
        def custom_sizeof(value):
            calls.append(value)
            raise AssertionError("custom size callback invoked")
        class CustomFloat64(float):
            def __sizeof__(self):
                calls.append(self)
                raise AssertionError("custom NumPy scalar type invoked")
        entry = inputs._native_inputs.copy_plain
        self.assertIsNone(entry(self.events[0], self.budget, np.float64, custom_sizeof))
        self.assertIsNone(entry(self.events[0], self.budget, CustomFloat64, sys.getsizeof))
        self.assertIsNone(entry(CustomFloat64(1.0), self.budget, CustomFloat64, sys.getsizeof))
        self.assertIsNone(entry(self.events[0], self.budget, np.float32, sys.getsizeof))
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
