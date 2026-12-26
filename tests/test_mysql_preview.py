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

    def test_prepared_cursor_does_not_report_missing_bindings_as_success(self):
        # Exercise the real pinned Connector/Python prepared cursor. The
        # prepare/reset/execute calls below are deterministic metadata-only
        # fixtures, never a server or actual SQL execution.
        try:
            import mysql.connector as connector
            from mysql.connector.connection import MySQLConnection
            from mysql.connector.cursor import MySQLCursorPrepared
        except ImportError:
            self.skipTest("Official Connector/Python unavailable")
        def run(required, parameters, *, result_set=False):
            conn=MySQLConnection()
            cursor=MySQLCursorPrepared(conn)
            metadata={"statement_id":1,"num_params":required,
                      "parameters":[("parameter",3,None,None,None,None,1,0,63)]*required,"columns":[]}
            ok={"affected_rows":0,"insert_id":0,"warning_count":0,"status_flag":2}
            eof={"warning_count":0,"status_flag":2}
            columns=[("note",253,None,None,None,None,1,0,255)]
            result=(1,columns,eof) if result_set else ok
            with patch.dict(os.environ,{"PLAIN_MYSQL_PREVIEW":"1"},clear=True), \
                 patch.object(mysql_preview,"configuration",return_value={}), \
                 patch.object(connector,"connect",return_value=conn), \
                 patch.object(conn,"cursor",return_value=cursor), \
                 patch.object(conn,"cmd_stmt_prepare",return_value=metadata), \
                 patch.object(conn,"cmd_stmt_reset"), \
                 patch.object(conn,"cmd_stmt_close") as close, \
                 patch.object(conn,"get_row",side_effect=[(("Delivery café 📦",),None),(None,eof)]) as fetch, \
                 patch.object(conn,"cmd_stmt_execute",return_value=result) as execute:
                sql="select note from example" if result_set else ("insert into example values (?)" if required else "delete from example")
                try:
                    if required and not parameters:
                        with self.assertRaisesRegex(mysql_preview.Error,"Incorrect number of MySQL parameters"):
                            mysql_preview.query("mysql:///example",sql,parameters)
                        execute.assert_not_called()
                        fetch.assert_not_called()
                    else:
                        expected='[{"note": "Delivery café 📦"}]' if result_set else "[]"
                        self.assertEqual(mysql_preview.query("mysql:///example",sql,parameters),expected)
                        execute.assert_called_once()
                        if result_set:
                            self.assertEqual(fetch.call_count,2)
                        else:
                            fetch.assert_not_called()
                finally:
                    self.assertEqual(close.call_count,1)
        # Required bind omitted: Connector/Python returns before executing.
        run(1,())
        # Legitimate completed no-result statements (including zero affected
        # rows) must still return [].
        run(0,())
        run(1,(7,))
        # A valid result set initially has rowcount -1, but columns are
        # present; it must still be fetched normally.
        run(0,(),result_set=True)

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
