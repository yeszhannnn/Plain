"""Genuine Tree-sitter incremental + highlight smoke, without editor installation."""
import argparse
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
GRAMMAR = ROOT / "editors/tree-sitter-plain"
FIXTURE = ROOT / "tests/fixtures/editor_preview/unicode.eng"


def checked(command, cwd):
    return subprocess.run(command, cwd=cwd, check=True, capture_output=True, timeout=30).stdout


def smoke(tree_sitter, plain=None, wasm=False):
    ts = str(Path(tree_sitter).absolute())
    fixture = FIXTURE.read_bytes()
    expected = FIXTURE.with_suffix(".expected").read_bytes()
    tools = [[sys.executable, str(ROOT / "engc.py")]]
    if plain:
        tools.append([str(Path(plain).absolute())])
    for tool in tools:
        checked([*tool, "check", str(FIXTURE)], ROOT)
        assert checked([*tool, "run", str(FIXTURE)], ROOT) == expected

    with TemporaryDirectory(prefix="plain-tree-sitter-edit-") as tmp:
        directory = Path(tmp)
        # Change both an operator and the next line's spacing as a human editor
        # might; Tree-sitter's edit offsets are UTF-8 byte offsets.
        a = fixture.replace("×".encode(), b"times", 1).replace("\u00a0".encode(), b" ", 1)
        first = a.index(b"times")
        after_first = a[:first] + "×".encode() + a[first+5:]
        second = after_first.index(b"say 6 times 7.") + len(b"say")
        assert after_first[:second] + "\u00a0".encode() + after_first[second+1:] == fixture
        initial = directory / "initial.eng"
        initial.write_bytes(a)
        for flags in ([[], ["--wasm"]] if wasm else [[]]):
            parse = [ts, "parse", *flags, "-p", "."]
            cold = checked([*parse, str(FIXTURE)], GRAMMAR)
            incremental = checked([*parse, str(initial), "--edits",
                                   f"{first} 5 ×", f"{second} 1 \u00a0"], GRAMMAR)
            assert cold == incremental and b"ERROR" not in cold
            print(f"{'Wasm' if flags else 'Native'} incremental and cold parse agree")
        query = checked([ts, "query", "-p", ".", "queries/highlights.scm", str(FIXTURE)], GRAMMAR)
        assert "operator, start: (0, 6), end: (0, 8), text: `×`".encode() in query
        assert b"string" in query
        print("Real keyword, operator and string captures; linked compiler stdout exact.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree_sitter", help="Existing Tree-sitter CLI executable")
    parser.add_argument("--plain", help="Optional existing matching Rust CLI executable")
    parser.add_argument("--wasm", action="store_true", help="Use already installed Tree-sitter WASI toolchain")
    args = parser.parse_args()
    smoke(args.tree_sitter, args.plain, args.wasm)
