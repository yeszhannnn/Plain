#!/usr/bin/env python3
"""engc: compiler for Plain, a programming language written as plain English.

Usage:
    engc.py migration-preview FILE [--rename TABLE OLD NEW] inspect managed SQLite changes
    engc.py migration-rename FILE TABLE OLD NEW  apply one managed column rename
    engc.py migrate-edition FILE --from 2026 --to 2027 [--write NEW_DIRECTORY]
    engc.py --edition 2026|2027 COMMAND FILE   check, run, build, ir, core or explain
    engc.py profile FILE [ARGS...]   run the program and show which sentences and functions take the processor time
    engc.py run   FILE [ARGS...]      run the program right away
    engc.py build FILE [-o OUT] [--profile debug|release | --target wasm|windows]
                                      compile to a native executable (LLVM + clang), or to WebAssembly
    engc.py ir    FILE                print the LLVM IR       (alias: --emit-llvm)
    engc.py core  FILE                print the Core IR       (alias: --dump-core)
    engc.py explain FILE              show how each sentence was read, with brackets
    engc.py fmt   FILE [--check]      lay the program out the one standard way (the words stay)
    engc.py check FILE [--strict] [--all-type-errors] [--json]       only check the program
    engc.py test  [FILE|DIR]        run app or function tests with fresh state for each case
    engc.py test  FILE --fixtures JSON  run one test file with isolated fixtures
    engc.py test  FILE --update-snapshot NAME  refresh one named screen snapshot
    engc.py test  [FILE|DIR] --coverage [FILE.info]  show the lines and branches no test reached
    engc.py get   FILE                download the packages FILE uses; write plain.lock
    engc.py get   --locked FILE       restore a clean cache from plain.lock on GNU/Linux
    engc.py docs PACKAGE X.Y.Z       print versioned package API documentation
    engc.py search WORD               find packages in the registry
    engc.py audit FILE --advisories LOCAL.json [--json]   audit locked named packages offline
    engc.py publish FILE --name N --version V --url U
                                      the registry entry for a file you have put online
    engc.py debug FILE [ARGS...]      run sentence by sentence: breakpoints, stepping, names
    engc.py debug FILE --parallel [ARGS...]  the same in the native plain, background work on its own threads
    engc.py dap                       local stdio Debug Adapter Protocol
    engc.py mcp                       serve the tools to AI agents (Model Context Protocol, stdio)
    engc.py lsp                       serve editors (Language Server Protocol, stdio)

Telegram bots (programs with "when someone sends ...") read the token from the
TELEGRAM_BOT_TOKEN environment variable.
"""

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from plainc import interpreter  # noqa: E402
from plainc.core import dump_program, is_bot  # noqa: E402
from plainc.coverage import take  # noqa: E402
from plainc.errors import AmbiguityError, EngError  # noqa: E402
from plainc.parser import parse_program  # noqa: E402
from plainc.types import check  # noqa: E402


class Program:
    def __init__(self, prog, funcs, types, file):
        self.prog, self.funcs, self.types, self.file = prog, funcs, types, file

    @property
    def is_bot(self):
        return is_bot(self.prog)


def compile_source(src, file="", lx=None, *, strict=False, authored_through=None, test_mock=None, all_type_errors=False):
    prog, funcs = parse_program(src, file, lx, strict=strict, authored_through=authored_through, test_mock=test_mock)
    try:
        types = check(prog, funcs)
    except EngError as error:
        if all_type_errors and authored_through is None and test_mock is None:
            from plainc.type_errors import recover
            recover(src, file, lx, strict, error)
        raise
    if strict:
        from plainc.presence import check_presence
        check_presence(prog)
    return Program(prog, funcs, types, file)


def test(path, flags, coverage):
    from plainc.app_tests import run_tests
    if os.path.isdir(path):
        if flags:
            option = next((flag for flag in flags if flag in ("--update-snapshot", "--property", "--mock")), "--fixtures")
            raise EngError(f"Project test accepts no file options. Use {option} with one file.", 0, path)
        from plainc.test_discovery import run_project
        return run_project(path, compile_source, coverage)
    if flags[:1] == ["--property"]:
        if coverage is not None:
            raise EngError("Use --coverage without --property.", 0, path)
        from plainc.properties import run_property
        return run_property(path, flags[1:], compile_source)
    with open(path, encoding="utf-8") as f:
        source = f.read()
    if flags[:1] == ["--mock"]:
        from plainc.test_mocks import parse
        return run_tests(source, path, compile_source, mocks=parse(flags[1:], path), coverage=coverage)
    from plainc.fixtures import parse as parse_fixtures
    update = None
    if len(flags) >= 2 and flags[-2] == "--update-snapshot":
        flags, update = flags[:-2], flags[-1]
    return run_tests(source, path, compile_source, parse_fixtures(flags, path), update, coverage=coverage)


def compile_file(path, lx=None, *, strict=False, all_type_errors=False):
    with open(path, encoding="utf-8") as f:
        return compile_source(f.read(), path, lx, strict=strict, all_type_errors=all_type_errors)


def run(program, argv=(), out=sys.stdout, inp=sys.stdin):
    interpreter.run(program.prog, program.types, argv, out, inp)


def emit_llvm(program):
    from plainc import llvm
    return llvm.emit(program.prog, program.funcs, program.types, program.file)


def build(program, output, target=None, profile=None):
    from plainc import llvm
    llvm.build(program.prog, program.funcs, program.types, program.file, output, target, profile)


ALIASES = {"--emit-llvm": "ir", "--dump-core": "core"}


def format_program(src, program):
    """The program laid out the standard way; its Core IR must stay the same."""
    from plainc.fmt import layout
    from plainc.syntax import HERE as LEXICON_DIR
    # the layout comes from the sentences as read, before checking (which leaves out generic functions never used)
    parsed, _ = parse_program(src, program.file, as_written=True)
    text = layout(src, parsed, program.file, os.path.join(LEXICON_DIR, "lexicon.json"))
    if dump_program(compile_source(text, program.file).prog) != dump_program(program.prog):
        raise EngError("fmt would change what the program means, so it changed nothing. Please report this.")
    return text


def check_report(path, error=None):
    """The result of checking, as one line of JSON (compiler-rs prints the same)."""
    import json
    name = os.path.basename(path)
    if error is None:
        return json.dumps({"ok": True, "file": name}, ensure_ascii=False)
    def one(e):
        item = {"file": os.path.basename(e.file or path), "line": e.line or 0, "message": e.message,
                "ambiguous": isinstance(e, AmbiguityError)}
        if e.range is not None:
            item["range"] = e.range
        return item
    out = {"ok": False, **one(error)}
    if error.more:
        out["errors"] = [one(e) for e in [error] + error.more]
    return json.dumps(out, ensure_ascii=False)


def main(argv):
    if argv[:1] == ["migrate-edition"]:
        from plainc.edition_migration import main as migration
        return migration(argv[1:])
    if argv[:1] == ["_edition-migration"] and len(argv) >= 2:
        from plainc.edition_migration import main as migration
        return migration(argv[2:], [argv[1]])
    if argv[:1] == ["audit"]:
        from plainc.audit import cli
        return cli(argv[1:])
    if argv[:1] == ["docs"]:
        from plainc.package_docs import main as docs
        return docs(argv[1:])
    if argv == ["dap"]:
        import subprocess
        return subprocess.run([sys.executable, os.path.abspath(__file__), "_dap-worker"]).returncode
    if argv == ["_dap-worker"]:
        from plainc.dap import worker
        return worker()
    as_json = "--json" in argv
    argv = [a for a in argv if a != "--json"]
    lx = None
    if argv[:1] == ["--edition"]:
        if len(argv) < 2 or argv[1] not in ("2026", "2027"):
            print("Expected --edition 2026 or --edition 2027.", file=sys.stderr)
            return 2
        if len(argv) < 3 or argv[2] not in ("check", "run", "build", "ir", "core", "explain"):
            print("Use --edition before check, run, build, ir, core or explain.", file=sys.stderr)
            return 2
        if argv[1] == "2027":
            from plainc.syntax import HERE, Lexicon
            lx = Lexicon(os.path.join(HERE, "editions", "2027.json"))
        argv = argv[2:]
    if "--edition" in (argv[:2] if argv[:1] in (["run"], ["debug"], ["profile"]) else argv):
        print("Write --edition before the command.", file=sys.stderr)
        return 2
    profile = None
    options = argv[:2] if argv[:1] in (["run"], ["debug"], ["profile"]) else argv
    selectors = [i for i, a in enumerate(options) if a == "--profile" or a.startswith("--profile=")]
    if selectors:
        i = selectors[0]
        if (argv[0] != "build" or len(selectors) != 1 or i < 2 or argv[i] != "--profile"
                or argv[i - 1] == "-o" or i + 1 >= len(argv) or argv[i + 1] not in ("debug", "release")):
            print("Write: build FILE --profile debug or build FILE --profile release.", file=sys.stderr)
            return 2
        if "--target" in argv or sys.platform == "win32":
            print("Profiles need a native build on a non-Windows host.", file=sys.stderr)
            return 2
        profile = argv[i + 1]
    strict = argv[:1] == ["check"] and "--strict" in argv
    if strict:
        argv = [a for a in argv if a != "--strict"]
    if argv[:1] == ["mcp"]:
        from plainc import mcp
        mcp.serve()
        return 0
    if argv[:1] == ["lsp"]:
        from plainc import lsp
        lsp.serve()
        return 0
    if argv[:1] == ["test"]:
        coverage = take(argv)
        if len(argv) == 1:
            argv.append(".")
    if argv[:1] == ["get"] and "--locked" in argv[1:]:
        from pathlib import Path
        from plainc import locked_restore
        from plainc.syntax import Lexicon
        operands = [a for a in argv[1:] if a != "--locked"]
        if as_json or argv.count("--locked") != 1 or len(operands) != 1 or operands[0].startswith("-"):
            print(locked_restore.USAGE, file=sys.stderr)
            return 2
        try:
            n = locked_restore.restore(Path(operands[0]), locked_restore.download, Lexicon())
        except EngError as error:
            print(error.report(os.path.basename(operands[0])), file=sys.stderr)
            return 1
        except (OSError, ValueError) as error:
            print(str(error), file=sys.stderr)
            return 1
        print(f"restored {n} package{'' if n == 1 else 's'}; kept plain.lock")
        return 0
    if len(argv) < 2:
        print(__doc__.strip())
        return 2
    cmd, path = ALIASES.get(argv[0], argv[0]), argv[1]
    all_type_errors = cmd == "check" and "--all-type-errors" in argv[2:]
    if all_type_errors and argv.count("--all-type-errors") != 1:
        print("Use --all-type-errors once, after FILE.", file=sys.stderr)
        return 2

    if cmd in ("search", "publish"):
        from plainc import packages
        try:
            if cmd == "search":
                lines = packages.search(path, packages.download)
                print("\n".join(lines) if lines else f'No packages match "{path}".')
            elif "--upload-local" in argv[2:]:
                from plainc.publish_local import publish
                print(publish(path, argv[2:], compile_source))
            else:
                opt = lambda k: argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else ""
                print(packages.publish(path, opt("--name"), opt("--version"), opt("--url")))
        except EngError as e:
            print(e.report(os.path.basename(path)), file=sys.stderr)
            return 1
        except FileNotFoundError:
            print(f"I can't find the file {path}.", file=sys.stderr)
            return 1
        return 0
    if cmd == "get":
        from plainc import packages
        from plainc.syntax import Lexicon
        try:
            n = packages.get(path, packages.download, Lexicon())
        except EngError as e:
            print(e.report(os.path.basename(path)), file=sys.stderr)
            return 1
        except FileNotFoundError:
            print(f"I can't find the file {path}.", file=sys.stderr)
            return 1
        print(f"got {n} package{'' if n == 1 else 's'}; wrote plain.lock")
        return 0
    if cmd == "check" and as_json:
        try:
            compile_file(path, lx, strict=strict, all_type_errors=all_type_errors)
            print(check_report(path))
            return 0
        except EngError as e:
            print(check_report(path, e))
        except FileNotFoundError:
            print(check_report(path, EngError(f"I can't find the file {path}.", 0, path)))
        return 1
    try:
        if cmd in ("migration-preview","migration-rename"):
            import json
            import sqlite3
            from plainc.db_migrations import manifest, print_preview
            from plainc.db_renames import rename
            apply = cmd == "migration-rename"
            names = argv[2:] if apply else argv[3:] if argv[2:3] == ["--rename"] else None
            if as_json or (names is None and len(argv) != 2) or (names is not None and len(names) != 3):
                raise EngError("Use migration-preview FILE [--rename TABLE OLD NEW] or migration-rename FILE TABLE OLD NEW.",0,path)
            try:
                specs = manifest(compile_file(path))
                if names is None:
                    print_preview(specs)
                else:
                    print(json.dumps(rename(specs,*names,apply=apply),ensure_ascii=False,separators=(",",":")))
            except (OSError, ValueError, sqlite3.Error) as exc:
                raise EngError(f"Migration {'rename' if apply else 'preview'}: {exc}.", 0, path) from None
            return 0
        if cmd == "test":
            status = test(path, argv[2:], coverage)
            if coverage is not None:
                coverage.report()
            return status
        program = compile_file(path, lx, strict=strict, all_type_errors=all_type_errors)
        if cmd == "run":
            run(program, argv[2:])
        elif cmd == "profile":
            import subprocess
            import tempfile
            with tempfile.TemporaryDirectory(prefix="plain-cpu-") as d:
                exe = os.path.join(d, "program")
                build(program, exe, profile="cpu")
                child = subprocess.Popen([exe, *argv[2:]])
                while True:
                    try:
                        return child.wait()
                    except KeyboardInterrupt:       # Ctrl+C is for the program: it gives its report and stops
                        pass
        elif cmd == "debug":
            if argv[2:3] == ["--parallel"]:
                import shutil
                import subprocess
                if not sys.platform.startswith("linux") or not (native := shutil.which("plain")):
                    raise EngError("Debugging background work on its own threads needs the matching native Linux "
                                   "plain on PATH.", 0, path)
                return subprocess.run([native, "debug", path, *argv[2:]]).returncode
            from plainc.debug import debug
            return debug(program, argv[2:])
        elif cmd == "core":
            print(dump_program(program.prog))
        elif cmd == "fmt":
            with open(path, encoding="utf-8") as f:
                src = f.read()
            text = format_program(src, program)
            if text == src:
                print(f"{os.path.basename(path)} is already formatted.")
            elif "--check" in argv:
                print(f"{os.path.basename(path)} is not formatted.")
                return 1
            else:
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
                print(f"formatted {os.path.basename(path)}")
        elif cmd == "check":
            print(f"{os.path.basename(path)}: no problems found.")
        elif cmd == "explain":
            from plainc.explain import explain
            print(explain(program.prog, program.types, program.file))
        elif cmd == "ir":
            print(emit_llvm(program), end="")
        elif cmd == "build":
            target = argv[argv.index("--target") + 1] if "--target" in argv else None
            if target not in (None, "wasm", "windows"):
                print(f"I can build for this computer, wasm or windows, not for {target}.", file=sys.stderr)
                return 2
            default = os.path.splitext(path)[0] + {None: "", "wasm": ".wasm", "windows": ".exe"}[target]
            if profile:
                default += "." + profile
            out = argv[argv.index("-o") + 1] if "-o" in argv else default
            build(program, out, target, profile)
            print(f"built {out}")
        else:
            print(f"unknown command {cmd}\n\n{__doc__.strip()}")
            return 2
    except EngError as e:
        sys.stdout.flush()
        print(e.report(os.path.basename(path)), file=sys.stderr)
        return 1
    except FileNotFoundError:
        print(f"I can't find the file {path}.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
