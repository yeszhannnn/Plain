"""Exercise actual installer control flow with Linux fixture executables, not native Windows."""
import hashlib
import io
import os
import pathlib
import platform
import shutil
import subprocess
import tarfile
import tempfile
import unittest

PW = os.environ.get("PLAIN_TEST_PWSH") or shutil.which("pwsh")
source = pathlib.Path(__file__).resolve().parents[1] / "install.ps1"


@unittest.skipUnless(platform.system() == "Linux" and PW and shutil.which("tar") and shutil.which("curl"),
                     "needs Linux PowerShell, curl and tar")
class WindowsInstallerLinuxFixtures(unittest.TestCase):
    def test_local_mirror_and_installer_owned_state(self):
        for scenario in ("valid", "bad_hash", "marker_link", "marker_file", "payload_link", "outside_ready_link"):
            with tempfile.TemporaryDirectory(prefix="plain update ") as w:
                work = pathlib.Path(w)
                install = work / "old Plain"
                install.mkdir()
                (install/"bin").mkdir()
                old = install/"bin/plain.exe"
                old.write_text("#!/bin/sh\nprintf 'plain 1.0.0 (edition 2026)\\n'\n")
                old.chmod(0o755)
                (install/".plain-install").write_text("v1.0.0\n")
                project = work/"user project.eng"
                project.write_text('say "keep my project".\n')
                tool_dir = work/"tools"
                tool_dir.mkdir()
                for original, alias in (("curl", "curl.exe"), ("tar", "tar.exe")):
                    (tool_dir/alias).symlink_to(shutil.which(original))
                mirror = work/"mirror"
                tag = "v1.1.0"
                folder = mirror/tag
                folder.mkdir(parents=True)
                name = f"plain-{tag}-x86_64-windows"
                archive = folder/(name+".tar.gz")
                with tarfile.open(archive, "w:gz") as tar:
                    for path, content in {
                        "bin/plain.exe": b"#!/bin/sh\nif [ \"$1\" = --version ]; then echo 'plain 1.1.0 (edition 2026)'; else echo 'Plain is ready.'; fi\n",
                        "lib/plain/zig/zig.exe": b"placeholder",
                        "lib/plain/gc/lib/libgc.a": b"!<arch>\n"
                    }.items():
                        member = tarfile.TarInfo(name+"/"+path)
                        member.size = len(content)
                        member.mode = 0o755
                        tar.addfile(member, io.BytesIO(content))
                    if scenario in ("marker_link", "payload_link", "outside_ready_link"):
                        m = tarfile.TarInfo("ready.eng" if scenario == "outside_ready_link" else
                                            name+("/.plain-install" if scenario == "marker_link" else "/linked.eng"))
                        m.type = tarfile.SYMTYPE
                        m.linkname = str(project)
                        tar.addfile(m)
                    if scenario == "marker_file":
                        m = tarfile.TarInfo(name+"/.PLAIN-INSTALL")
                        payload = b"v1.1.0\n"
                        m.size = len(payload)
                        tar.addfile(m, io.BytesIO(payload))
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                if scenario == "bad_hash":
                    digest = "0"*64
                archive.with_name(archive.name+".sha256").write_text(digest+"  "+archive.name+"\n")
                env = dict(os.environ, OS="Windows_NT", PROCESSOR_ARCHITECTURE="AMD64", PROCESSOR_ARCHITEW6432="",
                           PLAIN_HOME=str(install), PLAIN_DOWNLOAD=mirror.as_uri(), PLAIN_VERSION=tag, PLAIN_NO_MODIFY_PATH="1",
                           PATH=str(tool_dir)+os.pathsep+os.environ["PATH"], HOME=str(work),
                           XDG_CONFIG_HOME=str(work/"config"), XDG_CACHE_HOME=str(work/"cache"), XDG_DATA_HOME=str(work/"data"),
                           POWERSHELL_TELEMETRY_OPTOUT="1")
                result = subprocess.run([PW,"-NoLogo","-NoProfile","-NonInteractive","-File",str(source),"-Update","-ExpectedCurrentVersion","1.0.0"], env=env, capture_output=True, text=True, timeout=30)
                version = subprocess.run([old,"--version"],capture_output=True,text=True).stdout.strip()
                self.assertEqual(result.returncode, 0 if scenario == "valid" else 1, result.stderr)
                self.assertEqual(version, "plain 1.1.0 (edition 2026)" if scenario == "valid" else "plain 1.0.0 (edition 2026)")
                self.assertEqual(project.read_text(), 'say "keep my project".\n')
                self.assertFalse(list(work.glob(".plain-stage-*")))
                self.assertFalse(pathlib.Path(str(install) + ".update-lock").exists())


if __name__ == "__main__":
    unittest.main()
