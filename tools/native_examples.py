"""Build console examples with plain, run them in their folders, and compare recorded output.
Used by CI on macOS (Linux runs the full test suite) and on each release archive: python3 tools/native_examples.py
PLAIN=/path/to/plain picks the plain to test."""

import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile

from example_fixtures import example_goldens

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples")
PLAIN = os.environ.get("PLAIN") or os.path.join(ROOT, "compiler-rs", "target", "release", "plain")
WORKER_REUSE_ONLY = {"python_worker/restart", "python_worker/limit",
                     "python_worker/rotate", "python_worker/timeout"}


def skip_reason(name):
    if name in WORKER_REUSE_ONLY and not sys.platform.startswith("linux"):
        return "the reusable Python worker is available on Linux"
    if name.startswith("xlsx/"):
        missing = [module for module in ("openpyxl", "xlsxwriter") if importlib.util.find_spec(module) is None]
        if missing:
            return "optional Excel bridge requires " + ", ".join(missing)
    return None


def example_environment(name, folder):
    env = os.environ.copy()
    if name.startswith("python_worker/") or name.startswith("xlsx/"):
        path = folder if name.startswith("python_worker/") else os.path.join(ROOT, "stdlib")
        env["PYTHONPATH"] = path + os.pathsep + env.get("PYTHONPATH", "")
        env["PLAIN_PYTHON"] = sys.executable
        env.pop("PLAIN_PYTHON_MODE", None)
        if (name.startswith("python_worker/") and sys.platform.startswith("linux")
                and name not in ("python_worker/scalar", "python_worker/batch")):
            env["PLAIN_PYTHON_MODE"] = "reuse"
    return env


def main():
    cases = example_goldens(EX)
    failed = skipped = 0
    with tempfile.TemporaryDirectory(prefix="plain-examples-") as out:
        for name, expected_path in cases.items():
            reason = skip_reason(name)
            if reason:
                skipped += 1
                print(f"skipped {name}: {reason}")
                continue
            base = os.path.join(EX, *name.split("/"))
            folder = os.path.dirname(base)
            env = example_environment(name, folder)
            if name.startswith("xlsx/"):
                work = tempfile.mkdtemp(prefix="xlsx-", dir=out)
                shutil.copyfile(os.path.join(folder, "book.json"), os.path.join(work, "book.json"))
                folder = work
            exe = os.path.join(out, name.replace("/", "__"))
            try:
                p = subprocess.run([PLAIN, "build", base + ".eng", "-o", exe], cwd=folder,
                                   capture_output=True, text=True, env=env, timeout=120)
            except subprocess.TimeoutExpired:
                failed += 1
                print(f"CAN'T BUILD {name}: timed out")
                continue
            if p.returncode != 0:
                failed += 1
                print(f"CAN'T BUILD {name}:\n{p.stderr}")
                continue
            input_path = expected_path[:-len(".expected")] + ".input"
            given = ""
            if os.path.exists(input_path):
                with open(input_path, encoding="utf-8") as f:
                    given = f.read()
            with open(expected_path, encoding="utf-8") as f:
                expected = f.read()
            try:
                got = subprocess.run([exe], input=given, capture_output=True,
                                     text=True, cwd=folder, env=env, timeout=120)
            except subprocess.TimeoutExpired:
                failed += 1
                print(f"DIFFERS {name}: timed out")
                continue
            if got.returncode == 0 and got.stdout == expected:
                print(f"ok      {name}")
            else:
                failed += 1
                print(f"DIFFERS {name} (exit code {got.returncode})")
                for k, (a, b) in enumerate(zip(expected.split("\n"), got.stdout.split("\n")), 1):
                    if a != b:
                        print(f"  line {k}: expected {a!r}\n          got      {b!r}")
                        break
                else:
                    print(f"  expected {len(expected)} letters, got {len(got.stdout)}")
                print("  " + got.stderr.strip()[:500])
    ran = len(cases) - skipped
    print(f"{ran - failed} of {ran} examples print what they should ({skipped} skipped)")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
