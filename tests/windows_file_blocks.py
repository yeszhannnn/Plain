"""Exercise binary, bounded, exclusive copy through the installed compiler."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile


def exercise(tool):
    with tempfile.TemporaryDirectory(prefix="plain file blocks ") as folder:
        root = Path(folder)
        data = bytes(range(256)) * 3 + b"tail"
        (root / "source.bin").write_bytes(data)
        (root / "destination folder").mkdir()
        program = root / "case.eng"

        def run(src, dst, size, limit, success):
            text = (f"copy file {json.dumps(src)} to new file {json.dumps(dst)} "
                    f"in blocks of {size} bytes up to {limit} bytes.\n")
            program.write_text(text, encoding="utf-8")
            result = subprocess.run([*tool, "run", str(program)], cwd=root,
                                    capture_output=True, text=True, timeout=90,
                                    env=dict(os.environ, PLAIN_NO_UPDATE_CHECK="1"))
            if success:
                assert result.returncode == 0, result.stderr
            else:
                assert result.returncode != 0 and "file" in result.stderr.lower(), result.stderr
            assert not list(root.rglob("*.plain-copy-*")), "copy left a stage behind"

        target = os.path.join("destination folder", "bounded.bin")
        run("source.bin", target, 17, 257, True)
        assert (root / target).read_bytes() == data[:257]
        run("source.bin", target, 17, 1, False)
        assert (root / target).read_bytes() == data[:257]
        run("source.bin", "source.bin", 17, 1, False)
        assert (root / "source.bin").read_bytes() == data
        run("source.bin", "destination folder/empty.bin", 17, 0, True)
        assert (root / "destination folder/empty.bin").read_bytes() == b""
        run("source.bin", "destination folder/full.bin", 29, 99999, True)
        assert (root / "destination folder/full.bin").read_bytes() == data
        run("missing.bin", "destination folder/missing.bin", 17, 1, False)
        assert not (root / "destination folder/missing.bin").exists()
        run("source.bin", "destination folder/invalid.bin", 0, 1, False)
        assert not (root / "destination folder/invalid.bin").exists()
        assert {p.name for p in (root / "destination folder").iterdir()} == {
            "bounded.bin", "empty.bin", "full.bin"}
        print("7 bounded binary copy cases passed")


if __name__ == "__main__":
    assert len(sys.argv) > 1, "pass the compiler command"
    exercise(sys.argv[1:])
