"""Host-independent format controls, not native Windows execution."""
import ntpath
import unittest
from unittest.mock import patch

from plainc import llvm


# Synthetic drive spellings independent of the host filesystem.
DRIVE = "C:" + "\\"
VERBATIM = "\\\\?\\" + DRIVE


class WindowsCompilerPaths(unittest.TestCase):
    def test_short_equivalent_drive_and_unc(self):
        examples = [(VERBATIM+relative, DRIVE+relative) for relative in
                    (r"Program Files\Plain\gc\include", r"plain\gc\lib", "", r"café 📦\gc\include")]
        examples += [
            (r"\\?\UNC\server\share\Plain\gc\include", r"\\server\share\Plain\gc\include"),
            ("\\\\?\\UNC\\server\\share\\", "\\\\server\\share\\"),
        ]
        for original, expected in examples:
            with self.subTest(original=original):
                self.assertEqual(llvm.ordinary_windows_compiler_directory(original), expected)

    def test_no_ambiguous_namespace_separator_or_device_conversion(self):
        examples = [VERBATIM+relative for relative in (
            r"Plain.\gc", r"Plain \gc", r" Plain\gc", r"a\..\gc", r"a\.\gc",
            r"a\\gc", r"a/gc", r"NUL.txt\gc", r"COM¹\gc", r"LPT9\gc",
            "\\", r"file:stream\gc", "unpaired-\ud800\\gc",
        )]
        examples += [
            DRIVE+r"Plain\gc\include", r"\\server\share\gc\include",
            r"\\?\Volume{GUID}\gc\include", r"\\?\GLOBALROOT\Device\Harddisk0",
            "\\\\.\\"+DRIVE+"Plain", r"\\?\C:relative", r"\\?\UNC\server",
            r"\\?\UNC\server\share.\gc",
        ]
        for original in examples:
            with self.subTest(original=original):
                self.assertEqual(llvm.ordinary_windows_compiler_directory(original), original)

    def test_utf16_length_and_child_headroom(self):
        for component in ("a"*224, "📦"*112):
            self.assertEqual(llvm.ordinary_windows_compiler_directory(VERBATIM+component), DRIVE+component)
        for component in ("a"*225, "📦"*113):
            self.assertEqual(llvm.ordinary_windows_compiler_directory(VERBATIM+component), VERBATIM+component)
        long_unc = "\\\\?\\UNC\\server\\share\\" + "a"*250
        self.assertEqual(llvm.ordinary_windows_compiler_directory(long_unc),long_unc)

    def test_windows_flags_keep_original_gc_root_for_filesystem_checks(self):
        gc = VERBATIM+r"Program Files\Plain\gc"
        with patch.dict("os.environ",{"PLAIN_WINDOWS_GC":gc}), \
             patch("plainc.llvm.sys.platform","win32"), patch("platform.machine",return_value="ARM64"), \
             patch("plainc.llvm.os.path.join",side_effect=ntpath.join), \
             patch("plainc.llvm.os.path.exists",return_value=True) as exists:
            flags, original = llvm.windows_flags()
            self.assertEqual(original,gc)
            exists.assert_called_once_with(gc+r"\lib\libgc.a")
            self.assertEqual(flags[0],"--target=aarch64-w64-mingw32")
            self.assertEqual(flags[-2:],[ "-I", DRIVE+r"Program Files\Plain\gc\include"])

    def test_only_windows_compiler_directories_change(self):
        gc = VERBATIM+r"Program Files\Plain\gc"
        # On this host use ntpath's independent Windows joining semantics
        # while exercising the actual compiler -I/-L path wrapper.
        with patch("plainc.llvm.sys.platform","win32"), patch("plainc.llvm.os.path.join",side_effect=ntpath.join):
            self.assertEqual(llvm.compiler_gc_directory(gc,"include"), DRIVE+r"Program Files\Plain\gc\include")
            self.assertEqual(llvm.compiler_gc_directory(gc,"lib"), DRIVE+r"Program Files\Plain\gc\lib")
        with patch("plainc.llvm.sys.platform","linux"):
            self.assertEqual(llvm.compiler_gc_directory("/opt/plain/gc","include"),"/opt/plain/gc/include")


if __name__ == "__main__":
    unittest.main()
