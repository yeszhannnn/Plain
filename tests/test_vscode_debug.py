"""Check editor registration and run its selected command against a real debug fixture."""
import json
import shlex
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import os
import unittest

from test_dap import Client, drivers, FIXTURE


def descendants(pid):
    """Record the actual adapter subtree before stopping on Linux."""
    parents = {}
    for state in Path("/proc").glob("[0-9]*/stat"):
        try:
            fields = state.read_text().rsplit(")", 1)[1].split()
            parents.setdefault(int(fields[1]), set()).add(int(state.parent.name))
        except (OSError, IndexError, ValueError):
            continue
    found, pending = set(), [pid]
    while pending:
        children = parents.get(pending.pop(), set()) - found
        found.update(children)
        pending.extend(children)
    return found


@unittest.skipUnless(shutil.which("node"), "Node required for the editor extension")
class VisualDebugging(unittest.TestCase):
    def configured(self, driver, path):
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("vscode_debug_contract.js")), str(path), *driver],
            capture_output=True, text=True, timeout=10, check=True,
        )
        config = json.loads(result.stdout)
        self.assertEqual(config["command"], driver)
        self.assertEqual(config["launch"]["program"], str(path))
        client = Client(config["command"])
        self.addCleanup(client.close)
        return client, config["launch"]

    def test_process_backed_operations_fail_before_starting_in_dap(self):
        with tempfile.TemporaryDirectory(prefix="plain dap process ") as temp:
            work = Path(temp)
            (work / "probe_child.py").write_text(
                'from pathlib import Path\n'
                'def work(n):\n'
                '    Path("process-started").write_text("started", encoding="utf-8")\n'
                '    return n\n'
                'if __name__ == "__main__":\n'
                '    print(work(7))\n', encoding="utf-8")
            argv = [sys.executable, str(work / "probe_child.py")]
            shell = subprocess.list2cmdline(argv) if sys.platform == "win32" else shlex.join(argv)
            marker = work / "process-started"
            cases = [
                (f"run {json.dumps(shell)}.\n", "Shell commands are not supported", 1),
                (f"run {json.dumps(shell)} and remember the output as result.\nsay result.\n",
                 "Shell commands are not supported", 1),
                ('set work to the Python function "probe_child.work" taking a number and giving back a number.\n'
                 'say work applied to 7.\n', "Python calls are not supported", 2),
            ]
            for driver in drivers():
                for i, (source, expected, line) in enumerate(cases):
                    with self.subTest(driver=driver, case=i):
                        program = work / f"case-{i}.eng"
                        program.write_text(source, encoding="utf-8")
                        for mode in (("fresh", "reuse") if i == 2 else ("fresh",)):
                            env = {**os.environ, "PLAIN_PYTHON": sys.executable,
                                   "PLAIN_PYTHON_MODE": mode, "PYTHONDONTWRITEBYTECODE": "1"}
                            result = subprocess.run(
                                ["node", str(Path(__file__).with_name("vscode_dap_process.js")),
                                 str(program), expected, str(line), str(marker), *driver],
                                env=env, capture_output=True, text=True, timeout=20,
                            )
                            self.assertEqual(result.returncode, 0, result.stderr)
                            self.assertIn("authored error, clean session exit", result.stdout)
                            self.assertFalse(marker.exists())
            # The same programs outside DAP still execute normally.
            for i, _ in enumerate(cases):
                marker.unlink(missing_ok=True)
                result = subprocess.run([sys.executable, str(FIXTURE.parents[1] / "engc.py"), "run",
                                         str(work / f"case-{i}.eng")], cwd=work,
                                        env={**os.environ, "PLAIN_PYTHON": sys.executable, "PLAIN_PYTHON_MODE": "fresh",
                                             "PYTHONDONTWRITEBYTECODE": "1"},
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(marker.read_text(encoding="utf-8"), "started")

    def test_configured_adapter_steps_and_stops(self):
        main = FIXTURE / "main.eng"
        for driver in drivers():
            with self.subTest(driver=driver):
                client, launch = self.configured(driver, main)
                client.request("initialize", {"adapterID": "plain"})
                client.request("launch", launch)
                client.event("initialized")
                response = client.request("setBreakpoints", {"source": {"path": str(main)}, "breakpoints": [{"line": 2}]})
                self.assertTrue(response["breakpoints"][0]["verified"])
                client.request("configurationDone")
                self.assertEqual(client.event("stopped")["reason"], "breakpoint")
                client.request("stepIn", {"threadId": 1})
                self.assertEqual(client.event("stopped")["reason"], "step")
                stack = client.request("stackTrace", {"threadId": 1})["stackFrames"]
                self.assertEqual([(f["source"]["name"], f["line"]) for f in stack], [("outer.eng", 3), ("main.eng", 2)])
                reference = client.request("scopes", {"frameId": stack[0]["id"]})["scopes"][0]["variablesReference"]
                values = client.request("variables", {"variablesReference": reference})["variables"]
                self.assertIn(("number", "6"), [(v["name"], v["value"]) for v in values])
                children = descendants(client.process.pid) if sys.platform.startswith("linux") else set()
                if sys.platform.startswith("linux"):
                    self.assertTrue(children, "expected a live adapter worker before disconnect")
                client.request("disconnect", {"terminateDebuggee": True})
                self.assertEqual(client.process.wait(timeout=5), 0)
                for pid in children:
                    self.assertFalse(Path(f"/proc/{pid}").exists(), f"debug worker {pid} still exists")

    def test_spaced_path_invalid_arguments_and_terminate(self):
        with tempfile.TemporaryDirectory(prefix="plain debug ") as temporary:
            work = Path(temporary)
            for name in ("main.eng", "outer.eng", "leaf.eng"):
                shutil.copy(FIXTURE / name, work / name)
            for driver in drivers():
                with self.subTest(driver=driver):
                    client, launch = self.configured(driver, work / "main.eng")
                    client.request("initialize")
                    self.assertIn("Launch requires", client.request("launch", {**launch, "args": [7]}, ok=False))
                    client.request("launch", {**launch, "cwd": str(work), "args": ["a value with spaces"], "stopOnEntry": True})
                    client.event("initialized")
                    response = client.request("setBreakpoints", {"source": {"path": str(work / "leaf.eng")}, "breakpoints": [{"line": 3}]})
                    self.assertTrue(response["breakpoints"][0]["verified"])
                    client.request("configurationDone")
                    self.assertEqual(client.event("stopped")["reason"], "entry")
                    client.request("continue")
                    self.assertEqual(client.event("stopped")["reason"], "breakpoint")
                    stack = client.request("stackTrace")["stackFrames"]
                    self.assertEqual(Path(stack[0]["source"]["path"]).resolve(), (work / "leaf.eng").resolve())
                    reference = client.request("scopes", {"frameId": stack[0]["id"]})["scopes"][0]["variablesReference"]
                    values = {v["name"]: v["value"] for v in client.request("variables", {"variablesReference": reference})["variables"]}
                    self.assertEqual(values["number"], "6")
                    self.assertEqual(values["subtotal"], "9")
                    children = descendants(client.process.pid) if sys.platform.startswith("linux") else set()
                    if sys.platform.startswith("linux"):
                        self.assertTrue(children, "expected a live adapter worker before terminate")
                    client.request("terminate")
                    client.event("terminated")
                    self.assertEqual(client.process.wait(timeout=5), 0)
                    for pid in children:
                        self.assertFalse(Path(f"/proc/{pid}").exists(), f"debug worker {pid} still exists")
