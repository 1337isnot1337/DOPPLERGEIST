"""Frames carried over between overlapping chunks give the tracks of separately measured chunks."""
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from dopplergeist.advanced_discovery import dp_front
from dopplergeist.intake import intake_recording


VARIANT = "ridge_dp_accel_broad_final_v25"


@pytest.mark.parametrize("size_s,step_s", [(40.0, 20.0), (40.0, 20.03), (45.1, 40.0)])
def test_chunks_with_carried_frames_match_chunks_measured_alone(tmp_path, size_s, step_s):
    source = Path(__file__).parents[1] / "docs/site-media/livermore-r04.mp3"
    recording = intake_recording(source, tmp_path / "high", sample_rate_hz=24000)
    samples, rate = np.fromfile(recording.samples_path, dtype="<f4"), 24000
    size, step = round(size_s * rate), round(step_s * rate)
    chunks = [(first / rate, samples[first:first + size]) for first in range(0, len(samples) - size + step, step)]
    assert len(chunks) > 1

    def front(selected):
        view = SimpleNamespace(metadata=recording.metadata, source_nyquist_hz=recording.source_nyquist_hz,
                               iter_chunks=lambda *_: iter(selected))
        return dp_front(view, VARIANT)

    events, diagnostics = front(chunks)
    alone = [front([chunk]) for chunk in chunks]
    assert events
    assert [{**event, "event_id": None} for event in events] == [
        {**event, "event_id": None} for part, _ in alone for event in part]
    assert diagnostics == [entry for _, part in alone for entry in part]
