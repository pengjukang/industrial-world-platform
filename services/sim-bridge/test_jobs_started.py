"""Starting a job must never stop the live values.

OpenBLAS, the library under numpy, ends its threads at every fork of the process. A calculation that waits for them then
spins for ever and the service hangs. So the service runs it without threads, and starts jobs without forcing a fork.
"""

import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).parent

STORM = """
import main, os, subprocess, threading, numpy as np
def jobs():
    while True:
        subprocess.Popen(["true"], preexec_fn=lambda: None).wait()
threading.Thread(target=jobs, daemon=True).start()
a = np.random.rand(200, 200)
for _ in range(4000):
    a @ a
print("finished")
"""


class JobsStartedTest(unittest.TestCase):
    def test_no_job_forces_a_fork(self) -> None:
        for file in [*HERE.glob("*.py"), HERE.parents[1] / "scripts" / "trainer.py"]:
            if not file.name.startswith("test_"):
                self.assertIsNone(re.search(r"preexec_fn\s*=", file.read_text("utf-8")), file.name)

    def test_the_service_survives_forks_during_a_calculation(self) -> None:
        env = {k: v for k, v in os.environ.items() if k != "OPENBLAS_NUM_THREADS"}
        done = subprocess.run([sys.executable, "-W", "ignore", "-B", "-c", STORM], cwd=HERE, env=env, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(done.stdout.strip(), "finished", done.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
