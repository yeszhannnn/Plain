"""Native Qt unit and restart checks, without a display, HTTP, or a browser."""

from dataclasses import asdict
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "tests/desktop/notebook.eng"
sys.path.insert(0, str(ROOT))
from plainc.desktop_preview import compile_desktop
from plainc.desktop_model import read_model  # noqa: E402
from plainc.errors import EngError  # noqa: E402


class DesktopModel(unittest.TestCase):
    def test_translate_checked_screens_and_reject_unproved_effects(self):
        source = EXAMPLE.read_text(encoding="utf-8")
        model = compile_desktop(source, str(EXAMPLE))
        self.assertEqual((model.title, model.first_page, model.after_save, model.save_name),
                         ("Notebook", "Edit", "Saved", "notebook.json"))
        renamed = source.replace('"Saved"', '"Record"').replace('"Notebook"', '"Journal"')
        self.assertEqual(compile_desktop(renamed, str(EXAMPLE)).after_save, "Record")
        cases = [
            ('Use "unknown.eng".\n' + source, "imports are not supported"),
            (source.replace('in "notebook.json"', 'in "../notebook.json"'), "portable literal"),
            (source.replace('Remember everything', 'The app has accounts.\nRemember everything')
             + '\nOnly someone signed in can open the "Saved" screen.\n', "access rules"),
            (source.replace("  Set their memo to their draft.", '  Write "x" to the file "out.txt".'),
             "one text assignment"),
            (source.replace('  Go to the "Saved" screen.', '  Go to the "Unknown" screen.'),
             "Unknown"),
        ]
        for bad, error in cases:
            with self.subTest(error=error):
                with self.assertRaisesRegex(EngError, error):
                    compile_desktop(bad, str(EXAMPLE))


    def test_packaged_model_round_trip_and_malformed_model(self):
        model = compile_desktop(EXAMPLE.read_text(encoding="utf-8"), str(EXAMPLE))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "model.json"
            raw = asdict(model)
            path.write_text(json.dumps(raw), encoding="utf-8")
            self.assertEqual(read_model(path), model)
            for key, value in (("save_name", "../outside.json"), ("first_page", "missing"), ("pages", {"Edit": [["network"]]})):
                path.write_text(json.dumps({**raw, key: value}), encoding="utf-8")
                with self.assertRaisesRegex(OSError, "model is invalid"):
                    read_model(path)
            path.write_text('{"title":"one","title":"two"}', encoding="utf-8")
            with self.assertRaisesRegex(OSError, "model is invalid"):
                read_model(path)

    def test_build_rejects_invalid_source_and_existing_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            bad = root / "bad.eng"
            bad.write_text('say "not an app".\n', encoding="utf-8")
            output = root / "package"
            command = [sys.executable, str(ROOT / "tools/build_desktop_preview.py"), str(bad), "--output", str(output)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())
            output.mkdir()
            (output / "keep").write_text("existing", encoding="utf-8")
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((output / "keep").read_text(encoding="utf-8"), "existing")


@unittest.skipUnless(importlib.util.find_spec("PySide6"), "requires the actual PySide6 toolkit")
class DesktopQt(unittest.TestCase):
    def test_widgets_and_restart(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            runtime = directory / "qt-unit-runtime"
            runtime.mkdir(mode=0o700)
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_RUNTIME_DIR": str(runtime),
                   "PLAIN_NO_UPDATE_CHECK": "1", "XDG_CACHE_HOME": str(runtime / "cache")}
            first_bytes = None
            phases = ["write", "reload", "cannot-commit"]
            if sys.platform.startswith("linux"):
                phases.append("changed-path")
            for phase in phases:
                result = subprocess.run([sys.executable, str(EXAMPLE.with_name("probe.py")),
                                         phase, EXAMPLE, directory], cwd=directory, env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                reply = json.loads(result.stdout)
                self.assertEqual((reply["screen"], reply["platform"]), ("Saved", "offscreen"))
                self.assertIn("Qt ", reply["toolkit"])
                record = (directory / "notebook.json").read_bytes()
                if first_bytes is None:
                    first_bytes = record
                self.assertEqual(first_bytes, record)
                self.assertEqual(sorted(x.name for x in directory.iterdir()), ["notebook.json", "qt-unit-runtime"])
                print(reply, flush=True)

    def test_literal_buddy_label_and_keyboard_navigation(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            runtime = directory / "qt-unit-runtime"
            runtime.mkdir(mode=0o700)
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_RUNTIME_DIR": str(runtime),
                   "PLAIN_NO_UPDATE_CHECK": "1", "XDG_CACHE_HOME": str(runtime / "cache")}
            file = directory / "notebook.eng"
            source = EXAMPLE.read_text(encoding="utf-8")
            source = (source.replace('text box "Note"', 'text box "R&D"')
                      .replace('button "Save note"', 'button "Save & close"')
                      .replace('taps "Save note"', 'taps "Save & close"'))
            file.write_text(source, encoding="utf-8")
            result = subprocess.run([sys.executable, str(EXAMPLE.with_name("probe.py")),
                                     "literal-label", file, directory], cwd=directory, env=env,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(result.returncode, 0, result.stderr)
            reply = json.loads(result.stdout)
            self.assertEqual((reply["screen"], reply["platform"], reply["text"]),
                             ("Saved", "offscreen", "Keyboard draft"))
            self.assertEqual(json.loads((directory / "notebook.json").read_text(encoding="utf-8")),
                             {"format": 1, "value": "Keyboard draft"})
            print(reply, flush=True)

    def test_external_restore_refuses_stale_draft_and_reopens(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            runtime = directory / "qt-unit-runtime"
            runtime.mkdir(mode=0o700)
            env = {**os.environ, "QT_QPA_PLATFORM": "offscreen", "XDG_RUNTIME_DIR": str(runtime),
                   "PLAIN_NO_UPDATE_CHECK": "1", "XDG_CACHE_HOME": str(runtime / "cache")}
            path = directory / "notebook.json"
            path.write_text(json.dumps({"format": 1, "value": "Delivery café 📦 <b>literal</b> & intact"}),
                            encoding="utf-8")
            for phase, expected in (("external-change", "Restored backup"),
                                    ("external-reopen", "Updated after reopening"),
                                    ("external-final", "Updated after reopening")):
                result = subprocess.run([sys.executable, str(EXAMPLE.with_name("probe.py")),
                                         phase, EXAMPLE, directory], cwd=directory, env=env,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(result.returncode, 0, result.stderr)
                reply = json.loads(result.stdout)
                self.assertEqual((reply["screen"], reply["platform"]), ("Saved", "offscreen"))
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"format": 1, "value": expected})
                self.assertEqual(sorted(x.name for x in directory.iterdir()), ["notebook.json", "qt-unit-runtime"])
                print(reply, flush=True)

    def test_external_create_or_delete_refuses_overwrite(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from desktop_preview import LocalRecord
        entry = compile_desktop(EXAMPLE.read_text(encoding="utf-8"), str(EXAMPLE)).entry
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "notebook.json"
            record = LocalRecord(path, entry)
            try:
                path.write_bytes(b"another editor's data")
                with self.assertRaisesRegex(OSError, "changed outside this editor"):
                    record.save("Unsaved")
                self.assertEqual(path.read_bytes(), b"another editor's data")
            finally:
                record.close()
            path.write_text(json.dumps({"format": 1, "value": "Previously saved"}), encoding="utf-8")
            record = LocalRecord(path, entry)
            try:
                path.unlink()
                with self.assertRaisesRegex(OSError, "changed outside this editor"):
                    record.save("Unsaved")
                self.assertFalse(path.exists())
            finally:
                record.close()

    def test_corrupt_record_is_not_treated_as_an_empty_notebook(self):
        sys.path.insert(0, str(ROOT / "tools"))
        from desktop_preview import LocalRecord

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "notebook.json"
            entry = compile_desktop(EXAMPLE.read_text(encoding="utf-8"), str(EXAMPLE)).entry
            for bad in (b'{"format":1,"value":42}\n', b'{"format":1,"value":"a","value":"b"}\n'):
                path.write_bytes(bad)
                with self.assertRaisesRegex(OSError, "has not been replaced"):
                    LocalRecord(path, entry)
                self.assertEqual(path.read_bytes(), bad)
                self.assertEqual(list(Path(temp).iterdir()), [path])
