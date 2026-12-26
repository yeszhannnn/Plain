#!/usr/bin/env python3
"""A Qt preview backend for a checked Plain notebook-shaped app."""

import argparse
import json
import os
import stat
from pathlib import Path
import sys

from PySide6.QtCore import QIODevice, QLockFile, QSaveFile, Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QMainWindow, QPushButton, QStackedWidget, QVBoxLayout, QWidget

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from plainc.desktop_model import read_model, unique_object  # noqa: E402

def load_desktop(path):
    from plainc.desktop_preview import load_desktop as load_source
    return load_source(path)
from plainc.errors import EngError  # noqa: E402


class LocalRecord:
    """One process owns this record; replace atomically only after validation."""

    def __init__(self, path, entry):
        self.path = path
        self.entry = entry
        self.lock = QLockFile(str(path) + ".lock")
        if not self.lock.tryLock(0):
            raise OSError("Could not lock this notebook. Close another editor or check the local data directory.")
        try:
            self.value = self._read()
        except BaseException:
            self.close()
            raise

    def _read_bytes(self):
        try:
            if not stat.S_ISREG(self.path.lstat().st_mode):
                raise OSError("The notebook data path is not an ordinary local file.")
            with self.path.open("rb") as f:
                return f.read(65537)
        except FileNotFoundError:
            return None

    def _read(self):
        data = self._read_bytes()
        self._record_bytes = data
        if data is None:
            return ""
        try:
            if len(data) > 65536:
                raise ValueError
            doc = json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
            if (type(doc) is not dict or set(doc) != {"format", "value"} or type(doc["format"]) is not int
                    or doc["format"] != 1 or type(doc["value"]) is not str or self.entry.problem(doc["value"])):
                raise ValueError
            doc["value"].encode("utf-8")
        except (ValueError, UnicodeError, RecursionError):
            raise OSError("The saved notebook has an invalid record. It has not been replaced.") from None
        return doc["value"]

    def save(self, value):
        if self.entry.problem(value):
            raise ValueError(self.entry.problem(value))
        data = (json.dumps({"format": 1, "value": value}, ensure_ascii=False) + "\n").encode("utf-8")
        # A backup restore, deletion or other external edit can occur even
        # while the participating app holds its lock. Refuse stale saves and
        # nonregular destinations before QSaveFile opens the path. The
        # enclosing data directory must still be trusted.
        if self._read_bytes() != self._record_bytes:
            raise OSError("The saved notebook changed outside this editor. Close and reopen it before saving.")
        out = QSaveFile(str(self.path))
        out.setDirectWriteFallback(False)
        if not out.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(out.errorString())
        if out.write(data) != len(data):
            out.cancelWriting()
            raise OSError(out.errorString())
        if not out.commit():
            raise OSError(out.errorString())
        self._record_bytes = data
        self.value = value

    def close(self):
        self.lock.unlock()


def plain_label(value=""):
    label = QLabel(value)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    return label


def plain_button(value):
    return QPushButton(value.replace("&", "&&"))


class DesktopWindow(QMainWindow):
    def __init__(self, model, store):
        super().__init__()
        self.model = model
        self.store = store
        self.setWindowTitle(model.title)
        self.setMinimumSize(360, 230)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.pages = {}
        self.values = []
        self.links = {}  # Qt tests access the actual linked widgets.
        self.save_button = None
        self.screen = None
        for name, parts in model.pages.items():
            page = QWidget()
            rows = QVBoxLayout(page)
            for kind, *args in parts:
                if kind == "heading":
                    label = plain_label(args[0])
                    font = label.font()
                    font.setBold(True)
                    label.setFont(font)
                    rows.addWidget(label)
                elif kind == "value":
                    label = plain_label()
                    self.values.append(label)
                    rows.addWidget(label)
                elif kind == "entry":
                    self.editor = QLineEdit()
                    self.editor.setAccessibleName(model.entry.label)
                    # A QLabel buddy treats "&" as a mnemonic even with
                    # PlainText. The authored label is literal, like buttons.
                    label = plain_label(model.entry.label.replace("&", "&&"))
                    label.setBuddy(self.editor)
                    rows.addWidget(label)
                    rows.addWidget(self.editor)
                    self.error = plain_label()
                    rows.addWidget(self.error)
                    self.editor.returnPressed.connect(self.save)
                elif kind == "save":
                    self.save_button = plain_button(model.save_button)
                    self.save_button.clicked.connect(self.save)
                    rows.addWidget(self.save_button)
                elif kind == "link":
                    label, destination = args
                    button = plain_button(label)
                    button.clicked.connect(lambda _checked=False, target=destination: self.go(target))
                    self.links[name, label] = button
                    rows.addWidget(button)
            rows.addStretch()
            self.stack.addWidget(page)
            self.pages[name] = page
        self.go(model.first_page)

    def go(self, name):
        self.stack.setCurrentWidget(self.pages[name])
        self.screen = name
        for label in self.values:
            label.setText(self.store.value)
        if name == self.model.form_page:
            self.editor.setFocus(Qt.FocusReason.OtherFocusReason)

    def save(self):
        if self.screen != self.model.form_page:
            return
        value = self.editor.text()
        problem = self.model.entry.problem(value)
        if problem:
            self.error.setText(problem)
            self.editor.setFocus()
            return
        try:
            self.store.save(value)
        except (OSError, UnicodeError) as err:
            self.error.setText(f"Could not save this note: {err}")
            return
        self.error.clear()
        self.editor.clear()
        self.go(self.model.after_save)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    frozen = getattr(sys, "frozen", False)
    if not frozen:
        parser.add_argument("file", type=Path)
    parser.add_argument("--data-dir", type=Path, help="private application data directory")
    parser.add_argument("--check", action="store_true", help="check the authored app without opening a window")
    opts = parser.parse_args()
    if frozen:
        opts.file = Path(sys._MEIPASS) / "embedded" / "model.json"
    if not opts.check and opts.data_dir is None:
        parser.error("--data-dir is required unless --check is used")
    store = None
    try:
        model = read_model(opts.file) if frozen else load_desktop(opts.file)
        if opts.check:
            print(json.dumps({"title": model.title, "screens": list(model.pages), "memory": model.save_name}, ensure_ascii=False))
            return 0
        if sys.platform.startswith("linux") and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise OSError("A real graphical session is needed. No Linux DISPLAY or WAYLAND_DISPLAY is available.")
        if os.environ.get("QT_QPA_PLATFORM", "").split(":", 1)[0] in {"offscreen", "minimal", "minimalegl"}:
            raise OSError("A visible desktop needs a real Qt platform. Use the separate offscreen unit test for checks.")
        app = QApplication([sys.argv[0]])
        opts.data_dir.mkdir(parents=True, exist_ok=True)
        store = LocalRecord(opts.data_dir / model.save_name, model.entry)
        window = DesktopWindow(model, store)
        window.show()
        return app.exec()
    except (EngError, OSError, UnicodeError) as error:
        print(error.report(opts.file.name) if isinstance(error, EngError) else error, file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()


if __name__ == "__main__":
    sys.exit(main())
