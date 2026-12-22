"""Whole-recording spectrogram background for interactive web review.

The PNG is a display aid, not measurement data. It has exactly ``width`` by
``height`` pixels with no axes, margins or titles, so a browser can place
detected curve groups directly on top of it. Time runs left to right over
``0 .. duration_s``. Frequency runs bottom to top on a base-10 logarithmic
axis: the bottom row is ``f_min`` and the top row is ``f_max``.

The audio file is read in fixed 120 s slices, so peak memory does not grow with
recording length. Each slice is measured with
:func:`dopplergeist.discovery._spectrum`, which removes the stationary
per-frequency background, normalizes each frame by its robust (median/MAD)
noise scale and clips the contrast to ``[-4, 12]``. Contrast is rendered
through the 256-entry ``magma`` table at ``vmin=0, vmax=6`` and written as a
palette PNG, which keeps the dark background compact.

When the display grid is coarser than the analysis grid, each output cell
takes the maximum contrast over the frequency and time bins it covers (peak
hold). That keeps narrow moving traces visible without inventing measurement
values. Contrast is a display scale, not a probability.
"""
from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import tempfile

import numpy as np

from .discovery import _spectrum

__all__ = ["write_overview"]

# A slice of real audio is analysed at a time. The next slice starts one hop
# after the last frame centre of the previous one, so frame times are continuous
# without reading the whole recording into memory.
_CHUNK_S = 120.0
_DISPLAY_VMIN = 0.0
_DISPLAY_VMAX = 6.0


@dataclass(frozen=True)
class _SpectrumSettings:
    """Only the fields read by :func:`dopplergeist.discovery._spectrum`."""

    window_s: float
    hop_s: float
    min_frequency_hz: float
    max_frequency_hz: float


def _positive_real(name, value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a finite positive number") from None
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{name} must be a finite positive number")
    return number


def _positive_int(name, value):
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)):
        raise ValueError(f"{name} must be a positive integer")
    number = int(value)
    if number <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _row_starts(frequencies, f_min, f_max, height, scale="log"):
    """Map display rows onto contiguous linear FFT bins.

    ``scale="log"`` is the whole-recording overview; ``scale="linear"`` is the
    local group crop, where a narrow frequency band would otherwise occupy only
    a few log rows.
    """
    if len(frequencies) == 0:
        raise ValueError("Frequency range contains no analysis bin")
    if scale == "log":
        edges = np.geomspace(f_min, f_max, height + 1)
    elif scale == "linear":
        edges = np.linspace(f_min, f_max, height + 1)
    else:
        raise ValueError("scale must be 'log' or 'linear'")
    starts = np.searchsorted(frequencies, edges[:-1], side="left")
    # A row narrower than one FFT bin repeats its neighbour's start. numpy
    # reduceat then yields that single bin instead of an empty reduction.
    return np.minimum(starts, len(frequencies) - 1).astype(np.intp)


def _nearest_fill(display, touched):
    """Repeat the closest measured column into any untouched edge columns."""
    if not touched.any():
        raise RuntimeError("No spectrogram frame covered the display grid")
    if touched.all():
        return display
    index = np.arange(display.shape[1])
    measured = np.flatnonzero(touched)
    position = np.searchsorted(measured, index)
    left = measured[np.clip(position - 1, 0, len(measured) - 1)]
    right = measured[np.clip(position, 0, len(measured) - 1)]
    source = np.where(index - left <= right - index, left, right)
    return display[:, source]


def _save_png(path, display):
    """Write the display array as a margin-free dark palette PNG.

    The image is indexed directly through the 256-entry magma table, which is
    the same 8-bit table a matplotlib rendering would use. A palette PNG keeps
    the file small without changing the displayed colours. Array row 0 is
    ``f_min`` and is written to the bottom of the image.
    """
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import colormaps
    from PIL import Image

    normalized = np.clip(display, _DISPLAY_VMIN, _DISPLAY_VMAX) / (_DISPLAY_VMAX - _DISPLAY_VMIN)
    indices = np.rint(normalized * 255.0).astype(np.uint8)
    palette = (colormaps["magma"](np.linspace(0.0, 1.0, 256))[:, :3] * 255.0 + 0.5).astype(np.uint8)
    image = Image.fromarray(np.flipud(indices), mode="P")
    image.putpalette(palette.reshape(-1).tolist())
    # Level 6 takes a third of the time of ``optimize`` and adds about 3% to the file.
    image.save(path, format="PNG", compress_level=6)


def _atomic_output(path, writer):
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}-", suffix=path.suffix)
    os.close(descriptor)
    try:
        writer(temporary)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def write_overview(samples_path, sample_rate_hz, duration_s, output_dir, *, width=7200, height=800,
                   f_min=40.0, f_max=8000.0, window_s=2.0, hop_s=0.5) -> dict:
    """Render a whole-recording spectrogram background and axis metadata.

    ``samples_path`` must be a mono little-endian float32 file (normally the
    intake recording at 24 kHz). Only the first ``duration_s`` seconds are
    read. ``output_dir`` receives ``overview.png`` and ``overview.json``.
    Returns the metadata dictionary that was written.
    """
    rate = _positive_real("sample_rate_hz", sample_rate_hz)
    duration = _positive_real("duration_s", duration_s)
    width = _positive_int("width", width)
    height = _positive_int("height", height)
    low = _positive_real("f_min", f_min)
    high = _positive_real("f_max", f_max)
    window = _positive_real("window_s", window_s)
    hop = _positive_real("hop_s", hop_s)
    if low >= high:
        raise ValueError("f_min must be smaller than f_max")
    if high > 0.48 * rate:
        raise ValueError("f_max must not exceed 0.48 of the sample rate")
    if hop > window:
        raise ValueError("hop_s must not exceed window_s")
    window_samples = int(round(window * rate))
    hop_samples = int(round(hop * rate))
    if window_samples < 2 or hop_samples < 1:
        raise ValueError("window_s/hop_s are too short for this sample rate")
    bin_width = rate / window_samples
    if math.ceil(low / bin_width) > math.floor(min(high, 0.48 * rate) / bin_width):
        raise ValueError("Frequency range contains no analysis bin")
    expected_samples = int(round(duration * rate))
    if expected_samples < window_samples:
        raise ValueError("duration_s is shorter than one spectrogram window")

    source = Path(samples_path)
    if not source.is_file():
        raise FileNotFoundError(f"Sample file is not readable: {source}")
    size = source.stat().st_size
    if size == 0 or size % 4:
        raise ValueError("Sample file is not a mono little-endian float32 stream")
    available_samples = size // 4
    if available_samples < expected_samples:
        raise ValueError("Sample file is shorter than duration_s at sample_rate_hz")

    chunk_samples = max(int(round(_CHUNK_S * rate)), window_samples + hop_samples)
    frames_per_chunk = (chunk_samples - window_samples) // hop_samples + 1
    step_samples = frames_per_chunk * hop_samples
    settings = _SpectrumSettings(window_s=window, hop_s=hop,
                                 min_frequency_hz=low, max_frequency_hz=high)

    display = np.zeros((height, width), dtype=np.float32)
    touched = np.zeros(width, dtype=bool)
    row_starts = None
    with source.open("rb") as samples:
        start = 0
        while start + window_samples <= expected_samples:
            stop = min(start + chunk_samples, expected_samples)
            samples.seek(start * 4)
            chunk = np.fromfile(samples, dtype="<f4", count=stop - start)
            finite = np.isfinite(chunk)
            if not finite.all():
                raise ValueError(f"Non-finite sample at recording index {start + int(np.flatnonzero(~finite)[0])}")
            spectrum = _spectrum(chunk, rate, start / rate, settings)
            if spectrum is None:
                break
            if row_starts is None:
                row_starts = _row_starts(spectrum.frequency, low, high, height)

            # Max-pool the linear FFT rows into log display rows, then pool
            # frame centres into display columns.
            pooled = np.maximum.reduceat(spectrum.contrast, row_starts, axis=0)
            columns = np.floor(spectrum.time * (width / duration)).astype(np.int64)
            np.clip(columns, 0, width - 1, out=columns)
            group_starts = np.concatenate(([0], np.flatnonzero(np.diff(columns)) + 1))
            pooled = np.maximum.reduceat(pooled, group_starts, axis=1)
            for group, column in enumerate(columns[group_starts]):
                np.maximum(display[:, column], pooled[:, group], out=display[:, column])
                touched[column] = True
            if stop >= expected_samples:
                break
            start += step_samples

    if row_starts is None:
        raise ValueError("Recording did not yield a single spectrogram frame")
    display = _nearest_fill(display, touched)
    np.clip(display, _DISPLAY_VMIN, _DISPLAY_VMAX, out=display)

    destination = Path(output_dir)
    destination.mkdir(parents=True, exist_ok=True)
    image_path = destination / "overview.png"
    _atomic_output(image_path, lambda temporary: _save_png(temporary, display))

    rate_value = int(rate) if rate.is_integer() else rate
    payload = {
        "schema_version": 1,
        "image": "overview.png",
        "width": width,
        "height": height,
        "start_s": 0.0,
        "end_s": duration,
        "frequency_hz": [low, high],
        "scale": "log",
        "window_s": window,
        "hop_s": hop,
        "source_sample_rate_hz": rate_value,
    }
    metadata_path = destination / "overview.json"

    def write_metadata(temporary):
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, allow_nan=False, indent=2)
            handle.write("\n")

    _atomic_output(metadata_path, write_metadata)
    return payload


def write_group_crop(samples_path, sample_rate_hz, duration_s, output_path, *, start_s, end_s,
                     f_min, f_max, width=1200, height=600, window_s=2.0) -> dict:
    """Render a high-resolution local spectrogram crop for one review group.

    This is the zoom background for the group-focus dialog, not measurement
    data. Unlike the whole-recording overview it uses a linear frequency axis
    over the group's own band, so a 20 Hz-wide curve is visible at useful
    vertical resolution. The image has no axes or margins; ``write_group_crop``
    returns the exact time/frequency metadata the browser needs to place the
    measured curves.

    Audio is read in fixed 120 s slices so memory stays bounded even for a
    merged group that spans many minutes. Each output cell takes the maximum
    contrast of the analysis cells it covers (peak hold), preserving narrow
    traces. ``hop_s`` is chosen so the crop has roughly one analysis frame per
    output column while staying in ``[1/sample_rate_hz, min(0.25, window_s)]``.
    """
    rate = _positive_real("sample_rate_hz", sample_rate_hz)
    duration = _positive_real("duration_s", duration_s)
    width = _positive_int("width", width)
    height = _positive_int("height", height)
    window = _positive_real("window_s", window_s)
    low = _positive_real("f_min", f_min)
    high = _positive_real("f_max", f_max)
    try:
        start = float(start_s)
        end = float(end_s)
    except (TypeError, ValueError):
        raise ValueError("start_s and end_s must be finite numbers") from None
    if not math.isfinite(start) or not math.isfinite(end):
        raise ValueError("start_s and end_s must be finite numbers")
    if not 0.0 <= start < end <= duration:
        raise ValueError("The crop must satisfy 0 <= start_s < end_s <= duration_s")
    if low >= high:
        raise ValueError("f_min must be smaller than f_max")
    if high > 0.48 * rate:
        raise ValueError("f_max must not exceed 0.48 of the sample rate")
    if window * rate < 2:
        raise ValueError("window_s is too short for this sample rate")

    span = end - start
    # About one analysis frame per output column; cap the hop at 0.25 s for
    # short groups and at the window for an extremely short span.
    hop = min(0.25, max(1.0 / rate, span / width), window)
    window_samples = int(round(window * rate))
    hop_samples = max(1, int(round(hop * rate)))
    if hop_samples > window_samples:
        hop_samples = window_samples
    bin_width = rate / window_samples
    if math.ceil(low / bin_width) > math.floor(min(high, 0.48 * rate) / bin_width):
        raise ValueError("Frequency range contains no analysis bin")

    source = Path(samples_path)
    if not source.is_file():
        raise FileNotFoundError(f"Sample file is not readable: {source}")
    size = source.stat().st_size
    if size == 0 or size % 4:
        raise ValueError("Sample file is not a mono little-endian float32 stream")
    available_samples = size // 4
    expected_samples = min(available_samples, int(round(duration * rate)))
    if expected_samples < window_samples:
        raise ValueError("duration_s is shorter than one spectrogram window")

    settings = _SpectrumSettings(window_s=window, hop_s=hop_samples / rate,
                                 min_frequency_hz=low, max_frequency_hz=high)
    display = np.zeros((height, width), dtype=np.float32)
    touched = np.zeros(width, dtype=bool)
    row_starts = None
    samples = np.memmap(source, dtype="<f4", mode="r", shape=(available_samples,))
    first_sample = max(0, int(round((start - window) * rate)))
    last_sample = min(expected_samples, int(round((end + window) * rate)))
    chunk_samples = max(int(round(_CHUNK_S * rate)), window_samples + hop_samples)
    frames_per_chunk = (chunk_samples - window_samples) // hop_samples + 1
    step_samples = max(1, frames_per_chunk * hop_samples)
    position = first_sample
    try:
        while position + window_samples <= last_sample:
            stop = min(position + chunk_samples, last_sample)
            chunk = np.array(samples[position:stop], dtype=np.float32, copy=True)
            finite = np.isfinite(chunk)
            if not finite.all():
                raise ValueError(
                    f"Non-finite sample at recording index {position + int(np.flatnonzero(~finite)[0])}")
            spectrum = _spectrum(chunk, rate, position / rate, settings)
            if spectrum is None:
                break
            if row_starts is None:
                row_starts = _row_starts(spectrum.frequency, low, high, height, "linear")
            keep = ((spectrum.time >= start - 0.5 * hop)
                    & (spectrum.time <= end + 0.5 * hop))
            if keep.any():
                pooled = np.maximum.reduceat(spectrum.contrast[:, keep], row_starts, axis=0)
                columns = np.floor((spectrum.time[keep] - start) / span * width).astype(np.int64)
                np.clip(columns, 0, width - 1, out=columns)
                group_starts = np.concatenate(([0], np.flatnonzero(np.diff(columns)) + 1))
                pooled = np.maximum.reduceat(pooled, group_starts, axis=1)
                for group, column in enumerate(columns[group_starts]):
                    np.maximum(display[:, column], pooled[:, group], out=display[:, column])
                    touched[column] = True
            if stop >= last_sample:
                break
            position += step_samples
    finally:
        del samples

    if row_starts is None or not touched.any():
        raise ValueError("The crop did not yield a single spectrogram frame")
    display = _nearest_fill(display, touched)
    np.clip(display, _DISPLAY_VMIN, _DISPLAY_VMAX, out=display)

    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    _atomic_output(destination, lambda temporary: _save_png(temporary, display))
    rate_value = int(rate) if rate.is_integer() else rate
    payload = {
        "schema_version": 1,
        "image": destination.name,
        "width": width,
        "height": height,
        "start_s": start,
        "end_s": end,
        "frequency_hz": [low, high],
        "scale": "linear",
        "window_s": window,
        "hop_s": hop_samples / rate,
        "source_sample_rate_hz": rate_value,
    }
    metadata_path = destination.with_suffix(".json")

    def write_metadata(temporary):
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, allow_nan=False, indent=2)
            handle.write("\n")

    _atomic_output(metadata_path, write_metadata)
    return payload
