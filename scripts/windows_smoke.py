"""Exercise platform services without starting an analysis or generating audio."""
from concurrent.futures import ThreadPoolExecutor, wait
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import urlopen
from pathlib import Path

from dopplergeist.data_access import _index_pool, cache_lock
from dopplergeist.jobs import JobManager, read_json, result
from dopplergeist.resource_usage import process_peak_rss_kib
from dopplergeist.service import Handler
import dopplergeist.tiled_search  # noqa: F401


def check_windows_io(root):
    started = threading.Event()

    def acquire():
        started.set()
        with cache_lock(root / 'cache.lock'):
            pass

    # A cache owner can outlive the CRT's ten lock attempts.
    with ThreadPoolExecutor(1) as executor:
        with cache_lock(root / 'cache.lock'):
            waiter = executor.submit(acquire)
            assert started.wait(timeout=5)
            done, _ = wait([waiter], timeout=11)
            assert not done, 'cache lock returned while another worker held it'
        waiter.result(timeout=5)
    # Constructor only. Windows rejects more than 61 workers per executor.
    with _index_pool(64):
        pass

    path = root / 'result.json'
    result(root, 'running')
    old = path.read_bytes()

    def slow_download(source, name, download):
        # The HTTP client has not consumed any bytes yet.
        result(root, 'cancelled')
        assert source.read() == old

    handler = Handler.__new__(Handler)
    handler._send_file = slow_download
    handler._file(path, download=True)
    assert read_json(path)['status'] == 'cancelled'


with tempfile.TemporaryDirectory() as root:
    root = Path(root)
    if os.name == 'nt':
        check_windows_io(root)
    with cache_lock(root / 'cache.lock'):
        pass
    manager = JobManager(root / 'jobs')
    try:
        try:
            JobManager(root / 'jobs')
        except ValueError:
            pass
        else:
            raise AssertionError('second job manager acquired the same lock')
        process = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],
                                   start_new_session=(os.name != 'nt'),
                                   creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
        JobManager._stop(process)
        assert process.poll() is not None
    finally:
        manager.close()
    manager = JobManager(root / 'jobs')
    manager.close()
    assert process_peak_rss_kib() > 0
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    server = subprocess.Popen([sys.executable, '-c',
                               'from dopplergeist.cli import main; main()',
                               'serve', '--jobs', str(root / 'service-jobs'), '--port', str(port)],
                              start_new_session=(os.name != 'nt'),
                              creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == 'nt' else 0)
    try:
        for attempt in range(100):
            if server.poll() is not None:
                raise AssertionError(f'Service exited: {server.returncode}')
            try:
                with urlopen(f'http://127.0.0.1:{port}/', timeout=1) as response:
                    assert response.status == 200
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise AssertionError('Service did not start')
    finally:
        JobManager._stop(server)
print('Platform smoke checks passed')
