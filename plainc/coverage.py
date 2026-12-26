"""plain test --coverage: which lines and which sides of every "if" the tests reached.
The same as compiler-rs/src/coverage.rs."""
import json
import os
from threading import Lock

from .core import If, walk_stmts
from .errors import EngError
from .interpreter import Interpreter, run_in
from .packages import FOLDER

SIDES = ("if", "otherwise")


def local(path):
    """A file of the program itself, not of a package it uses."""
    path = os.path.abspath(path)
    return None if FOLDER in path.split(os.sep) else path


def shown(path):
    here = os.getcwd().rstrip(os.sep) + os.sep
    return (path[len(here):] if path.startswith(here) else path).replace(os.sep, "/")


class Coverage:
    def __init__(self, destination=None):
        self.destination = destination
        self.points = {}        # (file, line, "" or a side) -> was it reached
        self.lock = Lock()

    def expect(self, program, source, mocked=None):
        """What could be reached in a program made from this source (and the lines the tests added to it)."""
        main, last = os.path.abspath(program.file), source.count("\n") + 1
        points = set()
        bodies = [program.prog, *(sig.body for sig in program.funcs.sigs)]
        for body in bodies:
            for s in walk_stmts(body):
                line = getattr(s, "line", 0)
                file = local(s.file or program.file) if line else None
                if not file or (file == main and line > last) or (mocked and os.path.basename(file) == mocked):
                    continue
                points.add((file, line, ""))
                if isinstance(s, If) and s.written:
                    points.update((file, line, side) for side in SIDES)
        with self.lock:
            for point in points:
                self.points.setdefault(point, False)

    def read(self, log, mocked=None):
        try:
            with open(log, encoding="utf-8") as rows:
                reached = [tuple(json.loads(row)) for row in rows if row.endswith("\n")]
        except OSError:
            return              # the program stopped before its first sentence
        with self.lock:
            for point in reached:
                if point in self.points and not (mocked and os.path.basename(point[0]) == mocked):
                    self.points[point] = True

    def report(self):
        files = {}
        for (file, line, side), reached in sorted(self.points.items(), key=lambda p: (shown(p[0][0]), p[0])):
            files.setdefault(shown(file), {}).setdefault(line, {})[side] = reached
        lines = [row[""] for rows in files.values() for row in rows.values()]
        sides = [row[side] for rows in files.values() for row in rows.values() for side in SIDES if side in row]
        if not lines:
            return
        print(f"Coverage: {sum(lines)} of {len(lines)} lines, {sum(sides)} of {len(sides)} branches.")
        for name, rows in files.items():
            missed = []         # lines in a row that never ran are one entry
            for line, row in rows.items():
                if not row[""]:
                    if not missed:
                        missed = [line, line]
                    missed[1] = line
                    continue
                self.never(name, missed)
                missed = []
                for side, what in zip(SIDES, ("true", "false")):
                    if row.get(side) is False:
                        print(f'  {name}:{line} the "if" was never {what}.')
            self.never(name, missed)
        if self.destination:
            try:
                with open(self.destination, "w", encoding="utf-8", newline="\n") as f:
                    f.write(lcov(files))
            except OSError:
                raise EngError(f"I couldn't write the coverage to {self.destination}.") from None

    @staticmethod
    def never(name, missed):
        if missed:
            print(f"  {name}:{missed[0]}{f'-{missed[1]}' if missed[1] != missed[0] else ''} never ran.")


def lcov(files):
    """The format editors and CI services read."""
    out = []
    for name, rows in files.items():
        out += ["TN:", f"SF:{name}"]
        sides = [(line, k, row) for line, row in rows.items() for k, side in enumerate(SIDES) if side in row]
        for line, k, row in sides:
            out.append(f"BRDA:{line},0,{k},{int(row[SIDES[k]]) if row[''] else '-'}")
        out += [f"BRF:{len(sides)}", f"BRH:{sum(row[SIDES[k]] for _, k, row in sides)}"]
        out += [f"DA:{line},{int(row[''])}" for line, row in rows.items()]
        out += [f"LF:{len(rows)}", f"LH:{sum(row[''] for row in rows.values())}", "end_of_record"]
    return "\n".join(out + [""]) if out else ""


def take(args):
    """Take --coverage [FILE] out of the arguments."""
    if "--coverage" not in args:
        return None
    k = args.index("--coverage")
    named = k + 1 < len(args) and not args[k + 1].startswith("-") and not args[k + 1].endswith(".eng") \
        and not os.path.isdir(args[k + 1])
    destination = args[k + 1] if named else None
    del args[k:k + 1 + named]
    return Coverage(destination)


class Tracer(Interpreter):
    """Runs a program and notes what it reaches, at once: a test may stop it at any moment."""

    def __init__(self, program, log):
        super().__init__(program.prog, program.types)
        self.log, self.reached, self.paths, self.main_file = log, set(), {}, program.file

    def cover(self, s, side):
        file = self.paths.get(s.file)
        if file is None:
            file = self.paths[s.file] = os.path.abspath(s.file or self.main_file)
        point = file, s.line, side
        if point not in self.reached:
            self.reached.add(point)
            self.log.write(json.dumps(point) + "\n")
            self.log.flush()

    def stmt(self, s):
        if getattr(s, "line", 0):
            self.cover(s, "")
        if isinstance(s, If) and s.written:
            yes = bool(self.ev(s.cond))
            self.cover(s, SIDES[0] if yes else SIDES[1])
            self.run_block(s.then if yes else (s.else_ or []))
        else:
            super().stmt(s)


def run(program, log):
    """Run a program for a test; with a log, note what it reaches there."""
    if not log:
        import engc
        return engc.run(program)
    with open(log, "a", encoding="utf-8") as out:
        run_in(Tracer(program, out))
