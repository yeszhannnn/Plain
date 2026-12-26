"""Drive the real offscreen Qt widget event path, not a display/window test."""

import json
from pathlib import Path
import sys

from PySide6 import __version__ as PYSIDE_VERSION
from PySide6.QtCore import qVersion, Qt
from PySide6.QtGui import QAccessible
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

def no_python_network(event, _args):
    if event in {"socket.socket", "socket.bind", "socket.connect", "urllib.Request"}:
        raise AssertionError(f"No Python networking is permitted in this unit test: {event}")


sys.addaudithook(no_python_network)
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from desktop_preview import DesktopWindow, LocalRecord, load_desktop  # noqa: E402


def main():
    phase, notebook, directory = sys.argv[1:]
    app = QApplication(["Plain Qt unit test"])
    assert app.platformName() == "offscreen"
    model = load_desktop(notebook)
    path = Path(directory) / model.save_name
    record = LocalRecord(path, model.entry)
    text = "Delivery café 📦 <b>literal</b> & intact"
    try:
        win = DesktopWindow(model, record)
        win.show()
        app.processEvents()
        assert win.windowTitle() == model.title
        assert win.stack.currentWidget() is win.pages["Edit"]
        if phase == "literal-label":
            # A buddy label must keep literal punctuation and must not create
            # an implicit keyboard mnemonic that the authored screen omitted.
            label = next(w for w in win.findChildren(QLabel) if w.buddy() is win.editor)
            accessible = lambda widget, attribute: QAccessible.queryAccessibleInterface(widget).text(attribute)
            assert accessible(label, QAccessible.Text.Name) == "R&D"
            assert accessible(win.editor, QAccessible.Text.Name) == "R&D"
            assert accessible(win.editor, QAccessible.Text.Accelerator) == ""
            assert accessible(win.save_button, QAccessible.Text.Name) == "Save & close"
            win.save_button.setFocus()
            app.processEvents()
            QTest.keyClick(win.save_button, Qt.Key.Key_D, Qt.KeyboardModifier.AltModifier)
            app.processEvents()
            assert win.save_button.hasFocus()
            QTest.keyClick(win.save_button, Qt.Key.Key_Tab, Qt.KeyboardModifier.ShiftModifier)
            assert win.editor.hasFocus()
            text = "Keyboard draft"
            QTest.keyClicks(win.editor, text)
            QTest.keyClick(win.editor, Qt.Key.Key_Tab)
            assert win.save_button.hasFocus()
            QTest.keyClick(win.save_button, Qt.Key.Key_Space)
            assert win.screen == "Saved" and record.value == text
            assert json.loads(path.read_text(encoding="utf-8")) == {"format": 1, "value": text}
        elif phase == "write":
            assert record.value == ""
            QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
            assert not path.exists()
            assert win.screen == "Edit"
            assert win.error.text() == "Note is needed."
            assert win.editor.hasFocus()
            win.editor.setText("X" * 81)
            QTest.keyClick(win.editor, Qt.Key.Key_Return)
            assert not path.exists()
            assert win.error.text() == "Note must have 1 to 80 letters."
            win.editor.setText(text)
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
            assert win.screen == "Saved" and win.values[0].text() == ""
            QTest.mouseClick(win.links["Saved", "Back to edit"], Qt.MouseButton.LeftButton)
            assert win.screen == "Edit" and win.editor.text() == text
            QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
            assert win.screen == "Saved" and win.stack.currentWidget() is win.pages["Saved"]
            assert win.editor.text() == "" and win.error.text() == ""
            assert json.loads(path.read_text(encoding="utf-8")) == {"format": 1, "value": text}
            assert list(Path(directory).glob("notebook.json.*")) == [Path(directory) / "notebook.json.lock"]  # lock while window is live
            try:
                LocalRecord(path, model.entry)
            except OSError as error:
                assert "Could not lock" in str(error)
            else:
                raise AssertionError("a second editor should not own the same record")
        elif phase == "external-change":
            assert record.value == text
            backup = "Restored backup"
            draft = "Keep this unsaved draft"
            win.editor.setText(draft)
            restored = json.dumps({"format": 1, "value": backup}).encode("utf-8")
            path.write_bytes(restored)
            QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
            assert win.screen == "Edit" and win.editor.text() == draft
            assert "changed outside this editor" in win.error.text()
            assert path.read_bytes() == restored and record.value == text
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
        elif phase == "external-reopen":
            assert record.value == "Restored backup"
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
            assert win.values[0].text() == "Restored backup"
            QTest.mouseClick(win.links["Saved", "Back to edit"], Qt.MouseButton.LeftButton)
            text = "Updated after reopening"
            win.editor.setText(text)
            QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
            assert win.screen == "Saved" and record.value == text
            assert json.loads(path.read_text(encoding="utf-8")) == {"format": 1, "value": text}
        elif phase in ("reload", "external-final"):
            if phase == "external-final":
                text = "Updated after reopening"
            assert record.value == text
            before = path.read_bytes()
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
            assert path.read_bytes() == before
        elif phase == "changed-path":
            # An ordinary record can be replaced by a symlink while the
            # editor is open. Qt follows it unless the launcher refuses it.
            previous = path.with_name("previous-note.json")
            other = path.with_name("unrelated.json")
            before = path.read_bytes()
            path.rename(previous)
            other.write_bytes(b"unrelated data")
            path.symlink_to(other)
            try:
                draft = "Do not overwrite another file"
                win.editor.setText(draft)
                QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
                assert win.screen == "Edit" and win.editor.text() == draft
                assert win.error.text().startswith("Could not save this note:")
                assert path.is_symlink() and other.read_bytes() == b"unrelated data"
                assert previous.read_bytes() == before and record.value == text
            finally:
                path.unlink()
                previous.rename(path)
                other.unlink()
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
        elif phase == "cannot-commit":
            before = path.read_bytes()
            value = "This must stay as a draft"
            win.editor.setText(value)
            path.parent.chmod(0o500)
            try:
                QTest.mouseClick(win.save_button, Qt.MouseButton.LeftButton)
                assert win.screen == "Edit" and win.editor.text() == value
                assert win.error.text().startswith("Could not save this note:")
                assert path.read_bytes() == before
                assert record.value == text
            finally:
                path.parent.chmod(0o700)
            QTest.mouseClick(win.links["Edit", "View saved note"], Qt.MouseButton.LeftButton)
        else:
            raise AssertionError(phase)
        assert win.values[0].text() == text and win.values[0].textFormat() == Qt.TextFormat.PlainText
        print(json.dumps({"phase": phase, "toolkit": f"Qt {qVersion()} PySide {PYSIDE_VERSION}",
                          "platform": app.platformName(), "screen": win.screen, "text": win.values[0].text()}))
        win.close()
        app.processEvents()
    finally:
        record.close()


if __name__ == "__main__":
    main()
