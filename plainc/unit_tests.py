"""Screenless test cases. Compile expressions in their source file's scope."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from .app_tests import describe, equal_values, test_workers
from .errors import EngError
from .fixtures import seeded


def probe(source, case, path):
    # A new command closes a trailing implicit definition. Run it once after setup.
    name = "plainunitprobe"
    lower = source.lower()
    while name in lower:
        name += "z"
    lines = [source, "to " + name]
    locations = {}
    first = source.count("\n") + 1
    if not case.steps:
        raise EngError("Write at least one expectation.", case.line, path)
    for i, step in enumerate(case.steps):
        if step.kind not in ("equal", "raise"):
            raise EngError("Tests in Plain need an app with a screen.", step.line, path)
        start = len(lines)
        # The marker is absent from the user's source. Ordinary output is not an assertion.
        lines += [f'say "{name}{i}e:" and then (({step.other}) as json).',
                  "try the following.",
                  f'say "{name}{i}v:" and then (({step.value}) as json).',
                  "if something goes wrong",
                  f'say "{name}{i}x:" and then ((the error) as json).',
                  "that's all."]
        for offset in range(start, len(lines)):
            locations[first + offset] = step.line
    lines += ["that's all.", name + "."]
    return "\n".join(lines), name, locations


def results(case, name, output):
    rows = {}
    for line in output:
        if line.startswith(name):
            key, _, raw = line[len(name):].partition(":")
            rows.setdefault(key, []).append(raw)
    for i, step in enumerate(case.steps):
        expected = rows.get(f"{i}e", [])
        values, errors = rows.get(f"{i}v", []), rows.get(f"{i}x", [])
        if len(expected) != 1 or len(values) + len(errors) != 1:
            return f"line {step.line}: The test did not return both values."
        try:
            want, got = json.loads(expected[0]), json.loads((values or errors)[0])
        except ValueError:
            return f"line {step.line}: The test did not return JSON values."
        raises = step.kind == "raise"
        if raises != bool(errors) or not equal_values(want, got):
            lhs = ("error " if raises else "") + describe(want)
            rhs = ("error " if errors else "") + describe(got)
            return f"line {step.line}: Expected {lhs}, got {rhs}."
    return ""


def compile_probe(source, case, path, compile_source, mock=None):
    executable, name, locations = probe(source, case, path)
    try:
        program = compile_source(executable, path, **({"test_mock": mock} if mock else {}))
    except EngError as err:
        for issue in [err, *err.more]:
            if issue.file == path:
                issue.line = locations.get(issue.line, issue.line)
        raise
    return executable, name, program


def unit_child(path, log=""):
    import engc
    from .coverage import run
    source, mock = json.load(sys.stdin)
    run(engc.compile_source(source, path, test_mock=mock), log)


def run_units(source, path, cases, compile_source, fixtures=(), *, outcomes=None, mocks=None, coverage=None):
    root = str(Path(__file__).resolve().parents[1])
    # The child changes cwd; make the path absolute without folding symlink/..
    # components, which would change the directory used for local imports.
    source_path = os.path.abspath(path) if os.name == "nt" else os.path.join(os.getcwd(), path)
    child = [sys.executable, "-B", "-c", "import sys; sys.path.insert(0, sys.argv[2]); "
             "from plainc.unit_tests import unit_child; unit_child(sys.argv[1], sys.argv[3])", source_path, root]

    def prepare(case):
        mock = (mocks or {}).get(case.name)
        executable, name, program = compile_probe(source, case, path, compile_source, mock)
        if coverage is not None:
            coverage.expect(program, source, mock and mock[0])
        return case, json.dumps((executable, mock)), name, mock and mock[0]

    def execute(task):
        case, executable, name, mocked = task
        with tempfile.TemporaryDirectory() as notes, seeded("plain-unit-", fixtures, path, case.line) as working, \
                tempfile.TemporaryFile(mode="w+", encoding="utf-8") as output:
            log = os.path.join(notes, "coverage") if coverage is not None else ""
            try:
                proc = subprocess.run([*child, log], cwd=working, input=executable, text=True, encoding="utf-8",
                                      stdout=output, stderr=subprocess.DEVNULL, timeout=15,
                                      env=dict(os.environ, PYTHONIOENCODING="utf-8"))
                output.seek(0)
                problem = results(case, name, output)
                if not problem and proc.returncode:
                    problem = f"line {case.line}: The test process failed."
            except subprocess.TimeoutExpired:
                problem = f"line {case.line}: The test timed out."
            if coverage is not None:
                coverage.read(log, mocked)
        return problem

    failed = 0

    def report(case, problem):
        nonlocal failed
        failed += bool(problem)
        if outcomes is not None:
            outcomes.append(problem)
            return
        print(f"{'FAIL' if problem else 'PASS'} {case.name}")
        if problem:
            print(f"  {problem}")

    workers = test_workers()
    if workers == 1:
        for case in cases:
            report(case, execute(prepare(case)))
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for offset in range(0, len(cases), workers):
                batch = cases[offset:offset + workers]
                tasks = []
                issue = None
                for case in batch:
                    try:
                        tasks.append(prepare(case))
                    except EngError as error:
                        issue = error
                        break
                for case, problem in zip(batch, pool.map(execute, tasks)):
                    report(case, problem)
                if issue is not None:
                    raise issue
    if outcomes is None:
        print(f"{len(cases)} tests, {len(cases) - failed} passed, {failed} failed.")
    return int(failed > 0)
