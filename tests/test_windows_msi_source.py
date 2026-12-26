import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile, ZipInfo, BadZipFile
from xml.etree import ElementTree as X
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"tools"))
from windows_msi_source import generate

class SourceTests(unittest.TestCase):
    def fixture(self, tmp, version="0.4.3", arch="x64", extras=(), wrong_arch=False):
        base=Path(tmp); stem=f"plain-v{version}-{'x86_64' if arch=='x64' else 'aarch64'}-windows"
        zip_path=base/(stem+".zip"); stage=base/stem
        stage.mkdir()
        machine = 0x8664 if (arch == "x64") != wrong_arch else 0xaa64
        header = b"MZ" + b"\0"*58 + b"\x40\0\0\0" + b"PE\0\0" + machine.to_bytes(2,"little") + b"\0"*18 + b"\x0b\x02"
        with ZipFile(zip_path,"w") as z:
            for path in ("bin/plain.exe","lib/plain/zig/zig.exe","lib/plain/gc/lib/libgc.a"):
                data = header if path.endswith(".exe") else b"!<arch>\n"
                z.writestr(stem+"/"+path,data)
                f=stage/path; f.parent.mkdir(parents=True,exist_ok=True); f.write_bytes(data)
            for entry in extras: z.writestr(stem+"/"+entry,b"extra")
        pin = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        zip_path.with_suffix(".zip.sha256").write_text(pin+"  "+zip_path.name+"\n")
        return zip_path, stage, base/"out.wxs", version, arch, pin

    def test_metadata(self):
        ids={}
        for version,arch in (("0.4.3","x64"),("0.4.4","x64"),("0.4.3","arm64")):
            with tempfile.TemporaryDirectory() as t:
                args=self.fixture(t,version,arch); generate(*args)
                doc=X.parse(args[2]); pkg=doc.find(".//{*}Package")
                self.assertEqual(pkg.attrib["Scope"],"perUser")
                ids[version,arch]=pkg.attrib["UpgradeCode"]
                self.assertEqual(len(doc.findall(".//{*}Component")),3)
                self.assertEqual({f.attrib["Source"] for f in doc.findall(".//{*}File")}, {r"bin\plain.exe", r"lib\plain\zig\zig.exe", r"lib\plain\gc\lib\libgc.a"})
                env=doc.findall(".//{*}Environment"); self.assertEqual(len(env),1)
                self.assertEqual(env[0].attrib["System"],"no")
                self.assertEqual(env[0].attrib["Permanent"],"no")
                self.assertIsNone(doc.find(".//{*}RemoveFile"))
                self.assertEqual(doc.find(".//{*}MajorUpgrade").attrib["Schedule"],"afterInstallInitialize")
                with self.assertRaises(FileExistsError): generate(*args)
        self.assertEqual(ids["0.4.3","x64"],ids["0.4.4","x64"])
        self.assertNotEqual(ids["0.4.3","x64"],ids["0.4.3","arm64"])

    def test_case_only_upgrade_keeps_component_and_registry_identity(self):
        records=[]
        for version, path in (("0.4.3","Docs/README.md"),("0.4.4","docs/readme.md")):
            with tempfile.TemporaryDirectory() as t:
                args=self.fixture(t,version,extras=(path,))
                file=args[1]/path
                file.parent.mkdir()
                file.write_bytes(b"extra")
                generate(*args)
                doc=X.parse(args[2])
                directory=next(x for x in doc.findall(".//{*}Directory")
                               if x.get("Name").lower()=="docs")
                component=directory.find("{*}Component")
                registry=component.find("{*}RegistryValue")
                payload=component.find("{*}File")
                self.assertEqual(payload.get("Source"),path.replace("/",chr(92)))
                self.assertEqual(payload.get("Name"),file.name)
                self.assertEqual(registry.get("KeyPath"),"yes")
                records.append((directory.get("Id"),component.get("Id"),component.get("Guid"),
                                registry.get("Root"),registry.get("Key"),registry.get("Name"),
                                payload.get("Id")))
        self.assertEqual(records[0],records[1])

    @unittest.skipUnless(os.environ.get("PLAIN_WIX4_XSD"), "no offline WiX 4 schema supplied")
    def test_official_schema(self):
        from lxml import etree
        schema_bytes = Path(os.environ["PLAIN_WIX4_XSD"]).read_bytes()
        self.assertEqual(hashlib.sha256(schema_bytes).hexdigest(),
                         "4a06f3e09e9b5c2c33d18b080fc4f801d488b9577d1689fa61bf3db0fabca16a")
        schema = etree.XMLSchema(etree.fromstring(schema_bytes))
        for arch in ("x64", "arm64"):
            with tempfile.TemporaryDirectory() as tmp:
                args = self.fixture(tmp, arch=arch)
                generate(*args)
                doc = etree.parse(str(args[2]))
                schema.assertValid(doc)
                for element, field in (("Package", "Scope"), ("MajorUpgrade", "Schedule"),
                                       ("RegistryValue", "KeyPath"), ("Environment", "Part")):
                    node = doc.find(".//{*}" + element)
                    previous = node.get(field)
                    node.set(field, "invalid-enum")
                    self.assertFalse(schema.validate(doc), field)
                    node.set(field, previous)

    def test_wrong_architecture_and_bad_independent_digest(self):
        with tempfile.TemporaryDirectory() as t:
            args=self.fixture(t, wrong_arch=True)
            with self.assertRaisesRegex(ValueError, "wrong executable format or architecture"): generate(*args)
            self.assertFalse(args[2].exists())
        with tempfile.TemporaryDirectory() as t:
            args=self.fixture(t)
            with self.assertRaisesRegex(ValueError, "checksum mismatch"): generate(*args[:5], "0"*64)
            self.assertFalse(args[2].exists())

    def test_zip_directory_header_and_payload(self):
        for variant in ("valid", "local-name", "directory-data"):
            with self.subTest(variant=variant), tempfile.TemporaryDirectory() as t:
                args=self.fixture(t)
                archive, stage, out=args[:3]
                (stage/"docs").mkdir()
                name=stage.name+"/docs/"
                with ZipFile(archive,"a") as z:
                    z.writestr(name,b"hidden" if variant=="directory-data" else b"")
                if variant=="local-name":
                    raw=archive.read_bytes()
                    self.assertEqual(raw.count(name.encode()),2)
                    archive.write_bytes(raw.replace(name.encode(),(stage.name+"/../x/").encode(),1))
                pin=hashlib.sha256(archive.read_bytes()).hexdigest()
                archive.with_suffix(".zip.sha256").write_text(pin+"  "+archive.name+"\n")
                if variant=="valid":
                    generate(*args[:5],pin)
                    self.assertTrue(out.is_file())
                else:
                    with self.assertRaises((ValueError,BadZipFile)):
                        generate(*args[:5],pin)
                    self.assertFalse(out.exists())

    def test_rejections(self):
        for bad in ("../escape","BIN/other","bin/CON.txt","bad//path","bin/plain.exe","bin/plain.exe/child"):
            with self.subTest(bad=bad), tempfile.TemporaryDirectory() as t:
                args=self.fixture(t, extras=(bad,))
                with self.assertRaises(ValueError): generate(*args)
        for version in ("256.1.1","1.256.1","1.1.65536","01.2.3","1.2.3-beta"):
            with self.subTest(version=version), tempfile.TemporaryDirectory() as t:
                args=self.fixture(t)
                with self.assertRaises(ValueError): generate(*args[:3],version,args[4],args[5])
        for failure in ("tamper","extra","symlink","checksum"):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as t:
                args=self.fixture(t)
                if failure=="tamper":
                    file=args[1]/"bin/plain.exe"; file.write_bytes(b"x"*file.stat().st_size)
                elif failure=="extra": (args[1]/"project.eng").write_text("extra")
                elif failure=="symlink": (args[1]/"bin/plain.exe").unlink(); (args[1]/"bin/plain.exe").symlink_to(args[1]/"lib/plain/zig/zig.exe")
                else: args[0].with_suffix(".zip.sha256").write_text("0"*64+"  "+args[0].name)
                with self.assertRaises(ValueError): generate(*args)
                self.assertFalse(args[2].exists())

if __name__=="__main__": unittest.main()
