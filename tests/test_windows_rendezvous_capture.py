"""The rendezvous collector must drain inherited writers after reaping the parent."""
import subprocess
import sys
import unittest

from windows_update_rendezvous import capture_rendezvous


class RendezvousCapture(unittest.TestCase):
    def test_waits_for_inherited_writer_to_close(self):
        # The grandchild keeps stderr open after the real parent exits.
        command = [sys.executable, "-c", """
import subprocess, sys
subprocess.Popen([sys.executable, "-c",
    "import sys, time; time.sleep(0.2); print('WAIT_COMPLETE', file=sys.stderr, flush=True); time.sleep(0.1)"],
    stdout=subprocess.DEVNULL)
print('PARENT_EXIT', file=sys.stderr, flush=True)
"""]
        self.assertEqual(capture_rendezvous(command), ["PARENT_EXIT", "WAIT_COMPLETE"])

    def test_refusal_and_nonzero_status(self):
        command = [sys.executable, "-c", "import sys; print('WAIT_REFUSED', file=sys.stderr); print('PARENT_EXIT', file=sys.stderr)"]
        self.assertEqual(capture_rendezvous(command), ["WAIT_REFUSED", "PARENT_EXIT"])
        with self.assertRaisesRegex(AssertionError, "failed"):
            capture_rendezvous([sys.executable, "-c", "import sys; print('failed', file=sys.stderr); sys.exit(7)"])

    def test_parent_timeout_is_not_success(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            capture_rendezvous([sys.executable, "-c", "import time; time.sleep(10)"], parent_timeout=0.1)
