"""Reuse the scalar fitter's exact incomplete-support result in a pure batch."""
import numpy as np


def incomplete_acoustic_rows(request, event_index, measurement, event, batch, row_count):
    """Identify only rows whose unchanged scalar fit returns before arithmetic.

    The existing prefix request establishes ordinary tracks, the original
    acoustic generator and unchanged fit hooks. Recheck that execution scope
    and its immutable measurement before bypassing per-row cache keys. A
    missing whole batch, custom hooks, malformed shapes or changed settings
    retain the scalar path and its original exception order.
    """
    if request is None or batch is None:
        return None
    from . import matching, trial_prefix

    owner = matching._ridge_fit_cache.get()
    if (type(request) is not trial_prefix._Request or request.owner is not owner
            or type(owner) is not matching._RidgeFitCache
            or any(name in owner.__dict__ for name in ("fit", "acoustic_batch"))
            or not trial_prefix._canonical()
            or type(event_index) is not int or not 0 <= event_index < len(request.pairs)
            or type(row_count) is not int or row_count < 1):
        return None
    token = matching._prepared_score_input(measurement, event)
    if token is None or token is not request.pairs[event_index][1] or token.sample_count < 10:
        return None
    if type(batch) not in (tuple, list) or len(batch) != 2:
        return None
    factors, emissions = batch
    if any(type(value) is not np.ndarray or value.dtype != np.float64
           or value.shape != (row_count, token.sample_count)
           or not value.flags.c_contiguous or not value.flags.aligned for value in batch):
        return None
    # The scalar fitter checks nonfiniteness here, not positivity. Zero or
    # negative finite factors must still reach its existing numerical path.
    return ~np.all(np.isfinite(factors), axis=1) | ~np.all(np.isfinite(emissions), axis=1)


def incomplete_ridge_fit():
    """Return a fresh copy of the scalar fitter's incomplete-support evidence."""
    return {"score": -np.inf, "f0_hz": np.nan, "support_fraction": 0.0}


_CANONICAL_FUNCTIONS = (incomplete_acoustic_rows, incomplete_ridge_fit)
