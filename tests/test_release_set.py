"""Structural fixture tests only: these headers are not real executable programs."""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import release_set
from release_set import inspect, stage
from release_version import TARGETS, exe_name, metadata


TAG = "v1.0.0"


def header(target):
    arch, system = target.split("-")
    x64 = arch == "x86_64"
    if system == "linux":
        return b"\x7fELF\x02\x01" + b"\0"*12 + (62 if x64 else 183).to_bytes(2, "little") + b"\0"*44
    if system == "macos":
        return b"\xcf\xfa\xed\xfe" + (0x1000007 if x64 else 0x100000C).to_bytes(4, "little") + b"\0"*56
    return (b"MZ"+b"\0"*58+b"\x40\0\0\0"+b"PE\0\0" +
            (0x8664 if x64 else 0xAA64).to_bytes(2, "little")+b"\0"*18+b"\x0b\x02")


def gc_archive(target):
    if not target.endswith("-windows"):
        return b"!<arch>\n"
    machine = 0x8664 if target.startswith("x86_64-") else 0xAA64
    obj = machine.to_bytes(2, "little") + b"\x01\0" + b"\0" * 56
    member = b"gc.o/".ljust(16) + b"0".ljust(12) + b"0".ljust(6) + b"0".ljust(6)
    member += b"100644".ljust(8) + str(len(obj)).encode().ljust(10) + b"`\n"
    return b"!<arch>\n" + member + obj


def package(directory, target, fmt, mutate=lambda rows: rows):
    root = f"plain-{TAG}-{target}"
    path = directory / (root + "." + fmt)
    binary = header(target)
    rows = [(root+"/release.json", json.dumps(metadata(TAG, target, hashlib.sha256(binary).hexdigest())).encode()),
            (root+"/"+exe_name(target), binary),
            (root+"/lib/plain/zig/zig"+(".exe" if target.endswith("-windows") else ""),binary),
            (root+"/lib/plain/gc/lib/libgc.a",gc_archive(target)),
            (root+"/lib/plain/gc/include/gc.h",b"header")]
    rows = mutate(rows)
    if fmt == "zip":
        with zipfile.ZipFile(path,"w") as archive, warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for name, data in rows:
                archive.writestr(name, data)
    else:
        with tarfile.open(path,"w:gz") as archive:
            for name, data in rows:
                item = tarfile.TarInfo(name)
                item.size = len(data)
                archive.addfile(item, io.BytesIO(data))
    path.with_name(path.name+".sha256").write_text(f"{hashlib.sha256(path.read_bytes()).hexdigest()} *{path.name}\n")
    return path


class ReleaseSet(unittest.TestCase):
    def test_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            inputs=root/"inputs"
            for target in TARGETS:
                d=inputs/target
                d.mkdir(parents=True)
                path=package(d,target,"tar.gz")
                if target.endswith("-windows"):
                    path=package(d,target,"zip")
            stage(TAG,inputs,root/"dist")
            self.assertEqual(len(list((root/"dist").iterdir())),16)
            with self.assertRaises(ValueError):
                stage("v01.0.0",inputs,root/"bad")
            extra=d/"extra.zip"
            extra.touch()
            with self.assertRaises(ValueError):
                stage(TAG,inputs,root/"bad")
            extra.unlink()
            package(d, target, "zip", lambda rows: rows[:-1] + [(rows[-1][0], b"altered header")])
            with self.assertRaisesRegex(ValueError, "Windows ZIP and TAR payloads differ"):
                stage(TAG, inputs, root/"bad")
            self.assertFalse((root/"bad").exists())
            path=package(d, target, "zip")
            path.unlink()
            with self.assertRaises(ValueError):
                stage(TAG,inputs,root/"bad")

    def test_windows_gc_architecture(self):
        for target, wrong in (("aarch64-windows", "x86_64-windows"),
                              ("x86_64-windows", "aarch64-windows")):
            for fmt in ("tar.gz", "zip"):
                for data in (gc_archive(wrong), b"!<arch>\n",
                             gc_archive(target)[:-1], gc_archive(target) + b"x"):
                    with self.subTest(target=target, fmt=fmt, data=data[:8]), tempfile.TemporaryDirectory() as tmp:
                        path = package(Path(tmp), target, fmt,
                                       lambda rows: [(n, data if n.endswith("/libgc.a") else v) for n, v in rows])
                        with self.assertRaises(ValueError):
                            inspect(TAG, target, path)

    def test_member_failures(self):
        for fmt in ("tar.gz","zip"):
            for name,mutate in [
                ("missing",lambda r:r[:-1]),
                ("traversal",lambda r:r+[(r[0][0]+"/../evil",b"x")]),
                ("duplicate",lambda r:r+[r[0]]),
                ("case collision",lambda r:r+[(r[1][0].upper(),b"x")]),
                ("duplicate JSON",lambda r:[(r[0][0],r[0][1][:-1]+b',"schema":1}')]+r[1:]),
                ("architecture",lambda r:r[:2]+[(r[2][0],header("aarch64-windows"))]+r[3:]),
                ("metadata",lambda r:[(r[0][0],r[0][1].replace(b"v1.0.0",b"v2.0.0"))]+r[1:]),
            ]:
                with self.subTest(fmt=fmt,name=name), tempfile.TemporaryDirectory() as tmp:
                    path=package(Path(tmp),"x86_64-windows",fmt,mutate)
                    with self.assertRaises(ValueError):
                        inspect(TAG,"x86_64-windows",path)

    def test_zip_embedded_nul_member(self):
        # Raw replacement preserves the ZIP header lengths and member CRC.
        # Python truncates filename at NUL but stores the actual name separately.
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=package(root,"x86_64-windows","zip",
                         lambda rows: rows[:-1] + [(rows[-1][0]+"Xsuffix", rows[-1][1])])
            payload=path.read_bytes()
            self.assertEqual(payload.count(b"gc.hXsuffix"), 2)
            path.write_bytes(payload.replace(b"gc.hXsuffix", b"gc.h\0suffix"))
            path.with_name(path.name+".sha256").write_text(
                f"{hashlib.sha256(path.read_bytes()).hexdigest()} *{path.name}\n")
            with zipfile.ZipFile(path) as archive:
                self.assertTrue(archive.infolist()[-1].filename.endswith("/gc.h"))
                self.assertTrue(archive.infolist()[-1].orig_filename.endswith("\0suffix"))
            for inventory in (False, True):
                with self.subTest(inventory=inventory), self.assertRaises(ValueError):
                    inspect(TAG,"x86_64-windows",path,inventory=inventory)

    def test_zip_directory_header_and_payload(self):
        root_name=f"plain-{TAG}-x86_64-windows"
        for variant in ("valid", "local-name", "directory-data"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as tmp:
                path=package(Path(tmp),"x86_64-windows","zip",lambda rows:
                             rows+[(root_name+"/docs/",b"hidden" if variant=="directory-data" else b"")])
                if variant == "local-name":
                    # Keep the safe central name but replace the same-length
                    # local name with a different, traversal-shaped name.
                    raw=path.read_bytes()
                    name=(root_name+"/docs/").encode()
                    replacement=(root_name+"/../x/").encode()
                    self.assertEqual(len(name),len(replacement))
                    self.assertEqual(raw.count(name),2)
                    path.write_bytes(raw.replace(name,replacement,1))
                path.with_name(path.name+".sha256").write_text(
                    f"{hashlib.sha256(path.read_bytes()).hexdigest()} *{path.name}\n")
                for inventory in (False,True):
                    if variant == "valid":
                        inspect(TAG,"x86_64-windows",path,inventory=inventory)
                    else:
                        with self.assertRaises((ValueError, zipfile.BadZipFile)):
                            inspect(TAG,"x86_64-windows",path,inventory=inventory)

    def test_inspect_does_not_hash_one_archive_and_parse_an_incoming_replacement(self):
        for fmt in ("tar.gz", "zip"):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp)
                path=package(root,"x86_64-windows",fmt)
                replacement=root/"replacement"
                path.rename(replacement)
                path.write_bytes(b"not an archive")
                invalid=hashlib.sha256(path.read_bytes()).hexdigest()
                path.with_name(path.name+".sha256").write_text(f"{invalid} *{path.name}\n")
                real_digest=release_set.digest
                first=True

                def swap(stream):
                    nonlocal first
                    value=real_digest(stream)
                    if first:
                        first=False
                        self.assertEqual(value,invalid)
                        replacement.replace(path)
                    return value

                with patch.object(release_set,"digest",side_effect=swap):
                    with self.assertRaises((ValueError, OSError, zipfile.BadZipFile, tarfile.TarError)):
                        inspect(TAG,"x86_64-windows",path)

    def test_stage_rechecks_the_sidecar_copied_after_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            inputs=root/"inputs"
            for target in TARGETS:
                d=inputs/target
                d.mkdir(parents=True)
                package(d,target,"tar.gz")
                if target.endswith("-windows"):
                    package(d,target,"zip")
            real_inspect=release_set.inspect

            def swap_sidecar(tag,target,path,inventory=False):
                result=real_inspect(tag,target,path,inventory=inventory)
                if target=="x86_64-linux":
                    side=path.with_name(path.name+".sha256")
                    side.write_text(f"{'0'*64} *{path.name}\n")
                return result

            out=root/"dist"
            with patch.object(release_set,"inspect",side_effect=swap_sidecar):
                with self.assertRaises(ValueError):
                    stage(TAG,inputs,out)
            self.assertFalse(out.exists())

    def test_hash_and_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=package(Path(tmp),"x86_64-windows","zip")
            inspect(TAG,"x86_64-windows",path)
            side=path.with_name(path.name+".sha256")
            side.write_text(side.read_text().replace("*plain","*../plain"))
            with self.assertRaises(ValueError):
                inspect(TAG,"x86_64-windows",path)
            path=package(Path(tmp),"x86_64-windows","zip")
            path.write_bytes(path.read_bytes()+b"changed")
            with self.assertRaises(ValueError):
                inspect(TAG,"x86_64-windows",path)


if __name__ == "__main__":
    unittest.main()
