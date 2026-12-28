"""Optional CPU/CUDA parity check on an existing recorded-audio spectrogram."""
import os
from pathlib import Path

import numpy as np
import pytest
from scipy.ndimage import median_filter

from dopplergeist.advanced_discovery import local_median


@pytest.mark.parametrize("band", ["low", "high"])
@pytest.mark.parametrize("dtype", [np.float32, np.float64])
def test_optional_ptx_matches_scipy_on_recorded_spectra(monkeypatch, band, dtype):
    from dopplergeist import gpu_median

    fixture = Path(__file__).parent / "fixtures/real-curved-dp-aerosonic.npz"
    with np.load(fixture, allow_pickle=False) as recorded:
        image = recorded[band].astype(dtype)
    expected = median_filter(image, size=(31, 1), mode="nearest")
    # Exercise the hardware or its fallback using the original small excerpt.
    monkeypatch.setattr(gpu_median, "_MIN_BINS", image.size)
    monkeypatch.setenv("DOPPLERGEIST_MEDIAN_BACKEND", "ptx")
    counter = "calls" if gpu_median.available() else "fallbacks"
    before = gpu_median.info()[counter]
    result = local_median(image)
    assert result.dtype == expected.dtype and result.shape == expected.shape
    assert result.tobytes() == expected.tobytes()
    assert gpu_median.info()[counter] == before + 1


def test_recorded_spectrogram_median_parity(monkeypatch):
    path = os.environ.get("DOPPLERGEIST_REAL_SPECTROGRAM")
    if not path:
        pytest.skip("Set DOPPLERGEIST_REAL_SPECTROGRAM to a recorded-audio spectrogram")
    pytest.importorskip("cupy")
    image = np.load(path, allow_pickle=False)
    expected = median_filter(image, size=(31, 1), mode="nearest")
    monkeypatch.setenv("DOPPLERGEIST_MEDIAN_BACKEND", "cpu")
    np.testing.assert_array_equal(local_median(image), expected)
    monkeypatch.setenv("DOPPLERGEIST_MEDIAN_BACKEND", "cuda")
    np.testing.assert_array_equal(local_median(image), expected)
