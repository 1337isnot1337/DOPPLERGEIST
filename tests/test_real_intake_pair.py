"""One decode for both sample rates must equal two separate decodes of a real recording."""
import gzip
from pathlib import Path

import pytest

from dopplergeist.intake import AudioIntakeError, intake_pair, intake_recording

ROOT = Path(__file__).parents[1]
WINDOW = {"start_utc": "2026-09-08T20:00:00Z", "end_utc": "2026-09-08T20:01:00Z", "source": "user"}


@pytest.mark.parametrize("source", ["docs/site-media/livermore-r04.mp3",
                                    "tests/fixtures/real_lowrate_piston_1000hz.wav.gz"])
def test_one_decode_equals_two_decodes(tmp_path, source):
    audio = ROOT / source
    if audio.suffix == ".gz":
        unpacked = tmp_path / audio.stem
        unpacked.write_bytes(gzip.decompress(audio.read_bytes()))
        audio = unpacked
    reports = []
    pair = intake_pair(audio, tmp_path / "low", tmp_path / "high", time_window=WINDOW,
                       progress_callback=lambda **fields: reports.append(fields))
    separate = (intake_recording(audio, tmp_path / "a", time_window=WINDOW),
                intake_recording(audio, tmp_path / "b", sample_rate_hz=24000))
    for together, alone in zip(pair, separate):
        assert together.samples_path.read_bytes() == alone.samples_path.read_bytes()
        assert together.metadata == alone.metadata
        assert together.time_status == alone.time_status
        for diagnostics in (together.diagnostics, alone.diagnostics):
            diagnostics["decode"].pop("command")
        assert together.diagnostics == alone.diagnostics
    assert reports[0]["decoded_s"] == 0
    with pytest.raises(FileExistsError):
        intake_pair(audio, tmp_path / "low", tmp_path / "new")


def test_a_truncated_recording_leaves_no_cache(tmp_path):
    audio = tmp_path / "cut.flac"
    audio.write_bytes((ROOT / "tests/fixtures/aerosonic-propeller-7c293d-22s.flac").read_bytes()[:20000])
    with pytest.raises(AudioIntakeError):
        intake_pair(audio, tmp_path / "low", tmp_path / "high")
    assert not list((tmp_path / "low").iterdir()) and not list((tmp_path / "high").iterdir())
