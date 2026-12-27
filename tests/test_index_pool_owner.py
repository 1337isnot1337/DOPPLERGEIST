"""Pool workers must not outlive the process that owns the pool."""
import os
import signal
import subprocess
import sys

import pytest

OWNER = """
import os, time
from dopplergeist.data_access import _index_pool
if __name__ == "__main__":
    with _index_pool(2) as pool:
        busy = pool.submit(time.sleep, 600)
        pool.submit(os.getpid).result()
        print(*pool._processes, flush=True)
        busy.result()
"""


@pytest.mark.skipif(os.name == "nt", reason="Windows workers do not inherit the output pipe this test watches")
def test_busy_and_idle_workers_end_with_a_killed_owner():
    owner = subprocess.Popen([sys.executable, "-c", OWNER], stdout=subprocess.PIPE, text=True)
    workers = []
    try:
        workers = [int(pid) for pid in owner.stdout.readline().split()]
        assert len(workers) == 2
        owner.kill()
        # Every worker holds this pipe, so it ends only when all of them have.
        assert owner.communicate(timeout=30)[0] == ""
        workers = []
    finally:
        owner.kill()
        for pid in workers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
