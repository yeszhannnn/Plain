"""Exercise the Windows release shell layout with offline toolchain fixtures."""
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name != "nt" and
                     all(shutil.which(x) for x in ("bash", "tar", "sha256sum", "mv")),
                     "needs POSIX release shell tools for the offline fixture")
class WindowsPackLayout(unittest.TestCase):
    def test_toolchain_stays_in_place_after_first_execution(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text()
        windows = workflow.split("  build-windows:\n", 1)[1]

        def step(name, arch):
            match = re.search(r"      - name: " + re.escape(name) +
                              r"\n        run: \|\n((?:          [^\n]*\n)+)", windows)
            self.assertIsNotNone(match)
            return textwrap.dedent(match.group(1)).replace("${{ matrix.arch }}", arch).replace(
                "${{ matrix.sha }}", "0" * 64).replace("${{ matrix.wheel }}",
                "win_amd64" if arch == "x86_64" else "win_arm64")

        for arch in ("x86_64", "aarch64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                tools = root / "tools"
                tools.mkdir()
                shutil.copy(ROOT / "tools/build_gc.sh", tools)
                for name in ("README.md", "AGENTS.md", "SPEC.md", "COMPATIBILITY.md",
                             "VERSIONING.md", "LICENSE-MIT", "LICENSE-APACHE"):
                    (root / name).write_text("fixture")
                compiler = root / "compiler-rs/target" / f"{arch}-pc-windows-msvc/release"
                compiler.mkdir(parents=True)
                (compiler / "plain.exe").write_bytes(b"compiler fixture")
                source = root / "gc-8.2.8"
                (source / "include").mkdir(parents=True)
                (source / "extra").mkdir()
                (source / "include/gc.h").write_text("header")
                (source / "extra/gc.c").write_text("source")
                (source / "README.md").write_text("license")
                with tarfile.open(root / "source.tar.gz", "w:gz") as tar:
                    tar.add(source, arcname=source.name)
                shutil.rmtree(source)
                commands = root / "commands"
                commands.mkdir()

                def executable(path, script):
                    path.write_text("#!/bin/sh\nset -eu\n" + script)
                    path.chmod(0o755)

                # Fake only the downloaded tools, using the actual workflow and GC script.
                executable(commands / "python", '''
mkdir -p zig-wheel/ziglang/lib/libcxx zig-wheel/ziglang/lib/libcxxabi zig-wheel/ziglang/lib/tsan
cp "$FIXTURE_ZIG" zig-wheel/ziglang/zig.exe
''')
                executable(commands / "curl", 'cp source.tar.gz gc.tar.gz\n')
                executable(commands / "mv", '''
if [ -e "$1/.executed" ]; then
  echo "fixture refuses moving an executed toolchain" >&2
  exit 1
fi
exec "$REAL_MV" "$@"
''')
                fixture = root / "zig-fixture"
                executable(fixture, '''
touch "$(dirname "$0")/.executed"
case "$1" in
  cc)
    shift
    while [ "$1" != -o ]; do shift; done
    printf object > "$2"
    ;;
  ar) printf archive > "$3" ;;
  *) exit 1 ;;
esac
''')
                env = dict(os.environ, PATH=str(commands) + os.pathsep + os.environ["PATH"],
                           REAL_MV=shutil.which("mv"), FIXTURE_ZIG=str(fixture),
                           VERSION="dev", GITHUB_REF="refs/heads/main", GC_VERSION="8.2.8",
                           GC_SHA256=hashlib.sha256((root / "source.tar.gz").read_bytes()).hexdigest())
                for name in ("Prepare Zig and the GC", "Pack the Windows release"):
                    completed = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", step(name, arch)],
                                               cwd=root, env=env, capture_output=True, text=True)
                    self.assertEqual(completed.returncode, 0, completed.stderr)
                name = f"plain-dev-{arch}-windows"
                archive = root / f"dist/dev/{name}.tar.gz"
                with tarfile.open(archive) as tar:
                    self.assertEqual(tar.extractfile(f"{name}/bin/plain.exe").read(), b"compiler fixture")
                    self.assertEqual(tar.extractfile(f"{name}/lib/plain/gc/lib/libgc.a").read(), b"archive")
                    self.assertIn(f"{name}/lib/plain/zig/zig.exe", tar.getnames())
                    self.assertNotIn(f"{name}/lib/plain/zig/lib/libcxx", tar.getnames())
                self.assertEqual((archive.with_suffix(".gz.sha256")).read_text().split()[0],
                                 hashlib.sha256(archive.read_bytes()).hexdigest())


if __name__ == "__main__":
    unittest.main()
