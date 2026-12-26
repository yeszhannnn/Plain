"""Local MySQL preview contract controls; no test opens a database connection."""
from decimal import Decimal
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

from plainc import mysql_preview
from plainc.errors import EngError
from plainc.llvm import mysql_preview_headers

class MySQLPreviewControls(unittest.TestCase):
    def test_redacted_uri_before_driver_or_configuration(self):
        with patch.dict(os.environ, {"PLAIN_MYSQL_PREVIEW":"1"}, clear=True):
            for uri in ("mysql://ignored-user:placeholder-value@example", "MYsQl://ignored-user:placeholder-value@example", "mysql:///../unsafe",
                        "mysql:///abc?secret", "mysql:///"):
                with self.assertRaises(mysql_preview.Error) as failure:
                    mysql_preview.query(uri, "unused", ())
                self.assertEqual(str(failure.exception),
                    "The database said: Use mysql:///database with an ASCII database identifier (MySQL 0, ).")
        self.assertEqual(mysql_preview.database_name("mysql:///database_1"),"database_1")
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaisesRegex(mysql_preview.Error,"PLAIN_MYSQL_PREVIEW=1"):
                mysql_preview.query("mysql:///database_1","unused",())

    def test_exact_values_without_float_conversion(self):
        self.assertEqual(mysql_preview.cell(Decimal("1234567890123456.1234567890")),
                         "1234567890123456.1234567890")
        self.assertEqual(mysql_preview.cell(Decimal("0.0000000000")), "0.0000000000")
        self.assertEqual(mysql_preview.cell(-9223372036854775808), "-9223372036854775808")
        self.assertEqual(mysql_preview.cell("Delivery café 📦"), '"Delivery café 📦"')
        self.assertEqual(mysql_preview.cell(None), "null")
        self.assertEqual(mysql_preview.cell(b"binary"), "null")
        self.assertEqual(mysql_preview.param(-9223372036854775808,"Money:USD",2),
                         "-92233720368547758.08")
        self.assertEqual(mysql_preview.param(True,"Bool"),1)

    def test_text_cell_limit_counts_utf8_bytes_not_characters(self):
        limit = 16 * 1024 * 1024
        for value in ("a" * limit, "é" * (limit // 2)):
            with self.subTest(characters=len(value)):
                result = mysql_preview.cell(value)
                self.assertTrue(result == '"' + value + '"')
                self.assertEqual(len(result.encode("utf-8")), limit + 2)
                with self.assertRaisesRegex(mysql_preview.Error,
                                            "MySQL column exceeds preview size limit"):
                    mysql_preview.cell(value + "a")

    def test_large_binary_cell_remains_null(self):
        value = b"a" * (16 * 1024 * 1024 + 1)
        for binary in (value, bytearray(value), memoryview(value)):
            self.assertEqual(mysql_preview.cell(binary), "null")
        self.assertEqual(mysql_preview.cell(None), "null")
        self.assertEqual(mysql_preview.cell(Decimal("1234567890123456.1234567890")),
                         "1234567890123456.1234567890")

    def test_configuration_does_not_permit_transport_fallback(self):
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaisesRegex(mysql_preview.Error,"Configure one MySQL host"):
                mysql_preview.configuration()
        # No connections are created: this tests construction of an option map.
        with patch.dict(os.environ,{"PLAIN_MYSQL_HOST":"example.invalid",
                                   "PLAIN_MYSQL_USER":"test", "PLAIN_MYSQL_CA":"ca.file"},clear=True):
            cfg=mysql_preview.configuration()
            self.assertTrue(cfg["ssl_verify_cert"])
            self.assertTrue(cfg["ssl_verify_identity"])
            self.assertFalse(cfg["allow_local_infile"])
            self.assertTrue(cfg["autocommit"])
        with patch.dict(os.environ,{"PLAIN_MYSQL_HOST":"example.invalid",
                                   "PLAIN_MYSQL_USER":"test"},clear=True):
            with self.assertRaisesRegex(mysql_preview.Error,"Configure one MySQL host"):
                mysql_preview.configuration()

    def test_header_snapshot_is_default_off_and_content_sensitive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/"mysql"; root.mkdir()
            (root/"mysql.h").write_bytes(b"// header snapshot fixture\n")
            (root/"mysql_version.h").write_bytes(b"// version snapshot fixture\n")
            with patch.dict(os.environ,{"PLAIN_MYSQL_INCLUDE":tmp},clear=True):
                self.assertEqual(mysql_preview_headers(True),[])
            with patch.dict(os.environ,{"PLAIN_MYSQL_INCLUDE":tmp,"PLAIN_MYSQL_PREVIEW":"1"},clear=True):
                original=mysql_preview_headers(True)
                (root/"mysql.h").write_bytes(b"// changed header snapshot fixture\n")
                self.assertNotEqual(original,mysql_preview_headers(True))
                self.assertEqual(mysql_preview_headers(False),[])
            with patch.dict(os.environ,{"PLAIN_MYSQL_PREVIEW":"unexpected"},clear=True):
                with self.assertRaises(EngError):
                    mysql_preview_headers(True)

if __name__=="__main__":
    unittest.main()
