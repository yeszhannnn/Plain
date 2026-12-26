#!/usr/bin/env python3
"""Build a checked, native Qt preview into a local one-directory package."""

import argparse
from dataclasses import asdict
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from plainc.desktop_preview import load_desktop  # noqa: E402
from plainc.errors import EngError
from plainc.desktop_model import read_model  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--output", type=Path, required=True,
                        help="new output directory for the package")
    opts = parser.parse_args()
    out = opts.output.resolve()
    if opts.output.exists() or opts.output.is_symlink():
        parser.error("output directory already exists")
    try:
        model = load_desktop(opts.file)
    except (EngError, OSError, UnicodeError) as error:
        print(error.report(opts.file.name) if isinstance(error, EngError) else error, file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="plain-desktop-") as temporary:
        stage = Path(temporary)
        model_file = stage / "model.json"
        model_file.write_text(json.dumps(asdict(model), ensure_ascii=False), encoding="utf-8")
        if read_model(model_file) != model:
            raise ValueError("desktop model serialization changed the checked app")
        command = [sys.executable, "-m", "PyInstaller", "--onedir", "--name", "plain-desktop",
                   "--distpath", str(stage / "dist"), "--workpath", str(stage / "work"),
                   "--specpath", str(stage), "--paths", str(ROOT),
                   "--add-data", f"{model_file}:embedded",
                   "--exclude-module", "plainc.desktop_preview", "--exclude-module", "engc",
                   str(ROOT / "tools" / "desktop_preview.py")]
        result = subprocess.run(command, cwd=stage)
        if result.returncode:
            return result.returncode
        # The output must still be absent; never replace an existing package.
        shutil.copytree(stage / "dist" / "plain-desktop", out)
    print(f"Package built: {out.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
