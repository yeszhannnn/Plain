"""Build the examples as Windows programs on Linux, then run them on Windows and compare with what they should print.

    python3 tools/windows_examples.py build OUT     (Linux: needs MinGW-w64 and PLAIN_WINDOWS_GC, see SPEC 12.1)
    python tools/windows_examples.py run OUT        (Windows: runs every program built, in its example's folder)

PLAIN_WINE names a program that runs them (Wine), to try the second step on Linux. Examples that can't be Windows
programs are left out, with the reason."""

import importlib.util
import json
import os
import subprocess
import sys

from example_fixtures import example_goldens as classify_goldens

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX = os.path.join(ROOT, "examples")
RUN_WITH = [os.environ["PLAIN_WINE"]] if os.environ.get("PLAIN_WINE") else []
# examples that are not compared on Windows, and why
KNOWN = {f"python_worker/{name}": "one Python kept between calls is available on Linux"
         for name in ("errors", "limit", "restart", "rotate", "timeout")}
if not all(importlib.util.find_spec(name) for name in ("openpyxl", "xlsxwriter")):
    KNOWN["xlsx/book"] = "it needs openpyxl and xlsxwriter"
if RUN_WITH:
    KNOWN["dates"] = "Wine has no icu.dll, where Windows keeps its time zones"


def example_goldens():
    return classify_goldens(EX)


def examples():
    return list(example_goldens())


def environment(name):
    """The folders where the examples that call Python have their functions."""
    env = dict(os.environ)
    if name.startswith("python_worker/"):
        env["PYTHONPATH"] = os.path.join(EX, "python_worker")
    elif name.startswith("xlsx/"):
        env["PYTHONPATH"] = os.path.join(ROOT, "stdlib")
    return env


def build(out):
    plain = os.path.join(ROOT, "compiler-rs", "target", "release", "plain")
    tool = [plain] if os.path.exists(plain) else [sys.executable, os.path.join(ROOT, "engc.py")]
    out = os.path.abspath(out)      # each example is built in its own folder
    os.makedirs(out, exist_ok=True)
    built = []
    for name in examples():
        exe = os.path.join(out, name.replace("/", "__") + ".exe")
        p = subprocess.run([*tool, "build", name.split("/")[-1] + ".eng", "-o", exe, "--target", "windows"],
                           cwd=os.path.join(EX, os.path.dirname(name)), capture_output=True, text=True)
        if p.returncode == 0:
            built.append(name)
            print(f"built   {name}")
        elif "can't be built for Windows" in p.stderr:
            print(f"left out {name}: {p.stderr.strip().splitlines()[-1]}")
        else:
            print(f"FAILED  {name}:\n{p.stderr}")
            return 1
    with open(os.path.join(out, "built.json"), "w") as f:
        json.dump(built, f, indent=1)
    print(f"{len(built)} Windows programs in {out}")
    return 0


def run(out):
    with open(os.path.join(out, "built.json")) as f:
        built = json.load(f)
    goldens = example_goldens()
    failed = 0
    for name in built:
        if name in KNOWN:
            print(f"skipped {name}: {KNOWN[name]}")
            continue
        base = os.path.join(EX, *name.split("/"))
        golden = goldens[name]
        input_path = golden[:-len(".expected")] + ".input"
        given = ""
        if os.path.exists(input_path):
            with open(input_path, encoding="utf-8") as f:
                given = f.read()
        with open(golden, encoding="utf-8") as f:
            expected = f.read()
        exe = os.path.abspath(os.path.join(out, name.replace("/", "__") + ".exe"))
        p = subprocess.run([*RUN_WITH, exe], input=given.encode("utf-8"), capture_output=True, cwd=os.path.dirname(base),
                           timeout=120, env=environment(name))
        got = p.stdout.decode("utf-8", "replace").replace("\r\n", "\n")
        if p.returncode == 0 and got == expected:
            print(f"ok      {name}")
        else:
            failed += 1
            print(f"DIFFERS {name} (exit code {p.returncode})")
            for k, (a, b) in enumerate(zip(expected.split("\n"), got.split("\n")), 1):
                if a != b:
                    print(f"  line {k}: expected {a!r}\n          got      {b!r}")
                    break
            else:
                print(f"  expected {len(expected)} letters, got {len(got)}")
            if p.stderr:
                print("  " + p.stderr.decode("utf-8", "replace").strip()[:500])
    ran = len([n for n in built if n not in KNOWN])
    print(f"{ran - failed} of {ran} examples print the same on Windows")
    return 1 if failed else 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("build", "run"):
        print(__doc__.strip())
        sys.exit(2)
    sys.exit((build if sys.argv[1] == "build" else run)(sys.argv[2]))
