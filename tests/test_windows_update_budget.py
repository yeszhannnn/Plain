"""Check the encoded updater budget even when PowerShell is unavailable."""
import unittest

from windows_update_rendezvous import encode, helper, root, source


class WindowsUpdateBudget(unittest.TestCase):
    def test_embedded_update_command_fits(self):
        installer = (root / "install.ps1").read_text()
        body = helper.read_text()

        def combined(i, h):
            return "$script:PlainUpdateInstaller = {\n" + i.replace("\r\n", "\n") + "\n}\n" + h.replace("\r\n", "\n")

        for separator in ("\n", "\r\n"):
            with self.subTest(separator=repr(separator)):
                rendered = combined(installer.replace("\n", separator), body.replace("\n", separator))
                self.assertEqual(rendered, source)
                length = len(encode(rendered))
                self.assertLessEqual(length, 30000, f"Windows update command length: {length}")
