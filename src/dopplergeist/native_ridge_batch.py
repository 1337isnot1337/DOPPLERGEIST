"""Packed scalar-consistent ridge fits for private, ordinary scoring inputs."""
import numpy as np

from . import matching


(STATUS, SCORE, F0, DRIFT, DRIFT_RATE, REFERENCE, SPAN, CAP, RMSE, OUTLIER,
 SAMPLE_COUNT, INDEPENDENT_COUNT, DRIFT_AT_BOUND, SUPPORT) = range(14)
PACKED_WIDTH = COLUMN_COUNT = 14
PACKED_FIELDS = ("status", "score", "f0_hz", "source_drift_hz", "source_drift_hz_s",
                 "source_reference_emission_time_s", "source_span_s", "drift_bound_hz",
                 "rmse_hz", "outlier_fraction", "sample_count", "independent_sample_count",
                 "drift_at_bound", "support_fraction")
MAX_ACOUSTIC_VALUES = 262144

_native = matching._native_ridge_module
_fit_acoustic_batch = getattr(_native, "fit_acoustic_batch", None)
_CANONICAL_NATIVE = (_native, _fit_acoustic_batch)


def canonical_backend():
    """Recognize the unchanged scalar/batch native backend used by this path."""
    return (_native is not None and _fit_acoustic_batch is not None
            and _native is _CANONICAL_NATIVE[0] and _fit_acoustic_batch is _CANONICAL_NATIVE[1]
            and matching._native_ridge_module is _native
            and matching._CANONICAL_PREFIX_FUNCTIONS[-2] is _native
            and getattr(_native, "fit_acoustic_batch", None) is _fit_acoustic_batch
            and matching._native_fit_irls is matching._CANONICAL_NATIVE_IRLS
            and matching._native_fit_irls_batch is matching._CANONICAL_NATIVE_IRLS_BATCH)


def try_fit_acoustic_batch(measurement, event, factors, emissions, *, legacy_arithmetic=False):
    """Return contiguous numeric diagnostics, or None for the reference path.

    The caller keeps full-batch propagation and its support-error handling.
    Ordinary nonlegacy scalar and successful native batch fits share the same
    arithmetic. Legacy array powers, custom hooks/policies, unsupported layouts
    and numerical failures continue through the existing implementation.
    Each status-zero row means incomplete acoustic support, with precisely the
    scalar fitter's failed score/frequency/support evidence. No row dictionaries
    are allocated until the caller materializes a retained result.
    """
    if legacy_arithmetic is not False or not canonical_backend():
        return None
    private = matching._prepared_score_input(measurement, event)
    return _fit_prepared_acoustic_batch(private, factors, emissions)


def _fit_prepared_acoustic_batch(private, factors, emissions):
    """Fit a token already validated by the canonical packed-trial caller.

    The caller proves token currency, function identities and error policy.
    Numeric representations, shapes, budgets and native failures retain the
    same checks as the standalone entry point.
    """
    if private is None or private.sample_count < 10:
        return None
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or not value.flags.c_contiguous or not value.flags.aligned
           for value in (factors, emissions)):
        return None
    if (factors.ndim != 2 or emissions.shape != factors.shape or not len(factors)
            or factors.shape[1] != private.sample_count or factors.size > MAX_ACOUSTIC_VALUES):
        return None
    _, ridge, weight = private.selected
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or value.shape != (private.sample_count,) or not value.flags.c_contiguous
           or not value.flags.aligned for value in (ridge, weight)):
        return None
    output = np.empty((len(factors), COLUMN_COUNT), dtype=np.float64)
    low, high = private.bound_values
    try:
        success = _fit_acoustic_batch(factors, emissions, ridge, weight, low, high,
                                     private.sigma, private.fraction, private.independent, output)
    except (BufferError, TypeError, ValueError, OverflowError):
        return None
    return output if success else None


def materialize_row(packed, row):
    """Build only a retained row's original scalar diagnostic dictionary."""
    values = packed[row]
    if values[STATUS] == 0.0:
        return {"score": -np.inf, "f0_hz": np.nan, "support_fraction": 0.0}
    if values[STATUS] != 1.0:
        raise ValueError("Packed ridge row requires the reference fitter")
    return {"score": float(values[SCORE]), "f0_hz": float(values[F0]),
            "source_drift_hz": float(values[DRIFT]), "source_drift_hz_s": float(values[DRIFT_RATE]),
            "source_reference_emission_time_s": float(values[REFERENCE]),
            "source_span_s": float(values[SPAN]), "drift_bound_hz": float(values[CAP]),
            "drift_at_bound": bool(values[DRIFT_AT_BOUND]), "rmse_hz": float(values[RMSE]),
            "support_fraction": float(values[SUPPORT]), "sample_count": int(values[SAMPLE_COUNT]),
            "independent_sample_count": int(values[INDEPENDENT_COUNT]),
            "outlier_fraction": float(values[OUTLIER])}


_CANONICAL_FUNCTIONS = (canonical_backend, try_fit_acoustic_batch, materialize_row,
                        _fit_prepared_acoustic_batch)
