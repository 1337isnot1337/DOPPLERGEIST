import subprocess
import sys

import pytest

from dopplergeist.cli import main


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("--max-upload-mb", "0", "Value must be a positive integer"),
        ("--max-upload-mb", "-1", "Value must be a positive integer"),
        ("--port", "-1", "Port must be between 0 and 65535"),
        ("--port", "65536", "Port must be between 0 and 65535"),
    ],
)
def test_serve_rejects_invalid_limits_before_startup(monkeypatch, capsys, tmp_path, option, value, message):
    jobs = tmp_path / "jobs"
    monkeypatch.setattr(sys, "argv", ["dopplergeist", "serve", "--jobs", str(jobs), option, value])

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code == 2
    assert message in capsys.readouterr().err
    assert not jobs.exists()


@pytest.mark.parametrize("value", ["0", "-1"])
def test_analyze_rejects_nonpositive_upload_limit_before_startup(monkeypatch, capsys, tmp_path, value):
    jobs = tmp_path / "jobs"
    monkeypatch.setattr(sys, "argv", ["dopplergeist", "analyze", "not-needed.mp3", "--jobs", str(jobs),
                                    "--max-upload-mb", value])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "Value must be a positive integer" in capsys.readouterr().err
    assert not jobs.exists()


def test_a_job_gets_the_same_time_limit_everywhere(tmp_path):
    from inspect import signature

    from dopplergeist.contracts import MAX_RUNTIME_S
    from dopplergeist.jobs import JobManager
    from dopplergeist.service import serve

    assert MAX_RUNTIME_S == 4 * 3600
    assert JobManager(tmp_path).max_runtime_s == signature(serve).parameters["max_runtime_s"].default == MAX_RUNTIME_S
    for command in ("analyze", "search", "serve", "resume"):
        done = subprocess.run([sys.executable, "-m", "dopplergeist.cli", command, "--help"], capture_output=True, text=True)
        assert f"default: {MAX_RUNTIME_S}" in " ".join(done.stdout.split())
