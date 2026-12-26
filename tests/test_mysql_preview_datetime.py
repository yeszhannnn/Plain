"""Real Connector/Python packet decoder + native text parser fixtures.

No database connection is opened. The typed column and row bytes are raw
protocol controls, not a recording or claim of a live query.
"""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

from plainc import mysql_preview

ROOT=Path(__file__).resolve().parents[1]


def length_coded(text):
    # The small metadata and row fixture strings use the one-byte length form.
    return bytes([len(text)])+text


def column_packet(kind, scale, name):
    names=(b"def",b"",b"",b"",name.encode(),b"")
    return (b"\0"*4 + b"".join(length_coded(n) for n in names)
            + struct.pack("<BHIBHBxx",12,255,26,kind,0,scale))


def timestamp_packet(microsecond):
    data=struct.pack("<HBBBBB",2026,12,25,8,30,45)
    if microsecond:
        data+=struct.pack("<I",microsecond)
    return bytes([len(data)])+data


class MySQLPreviewDateTime(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from mysql.connector.constants import FieldType
            from mysql.connector.protocol import MySQLProtocol
        except ImportError:
            raise unittest.SkipTest("Official Connector/Python unavailable")
        cls.types=FieldType
        cls.protocol=MySQLProtocol()
        include=os.environ.get("PLAIN_MYSQL_TEST_INCLUDE")
        clang=shutil.which("clang")
        if not include or not clang:
            raise unittest.SkipTest("Set PLAIN_MYSQL_TEST_INCLUDE to official MySQL headers")
        cls.directory=cls.enterClassContext(tempfile.TemporaryDirectory(prefix="plain-mysql-datetime-"))
        cls.native=Path(cls.directory)/"datetime-fixture"
        built=subprocess.run([clang,"-std=c11","-Wall","-Wextra","-Werror","-I",include,
                              str(ROOT/"tests/mysql_datetime_fixture.c"),"-o",str(cls.native)],
                             capture_output=True,text=True,timeout=30)
        if built.returncode:
            raise AssertionError(built.stderr)

    def native_text(self,kind,scale,text):
        result=subprocess.run([str(self.native),str(kind),str(scale),text],
                              capture_output=True,text=True,timeout=5,check=True)
        return result.stdout.removesuffix("\n")

    def test_datetime_and_timestamp_declared_fraction_parity(self):
        # MySQL 8.0.46's prepared string conversion uses MYSQL_FIELD.decimals;
        # Connector/Python's public column description discards that precision.
        base="2026-12-25 08:30:45"
        for kind in (self.types.DATETIME,self.types.TIMESTAMP):
            for scale,microsecond,native_suffix,canonical_suffix in (
                (0,0,"",""),
                (1,100000,".1",".100000"),
                (3,123000,".123",".123000"),
                (3,0,".000",""),
                (6,7,".000007",".000007"),
                (6,0,".000000",""),
            ):
                with self.subTest(kind=kind,scale=scale,microsecond=microsecond):
                    metadata=self.protocol.parse_column(column_packet(kind,scale,"moment"))
                    self.assertIsNone(metadata[5])  # actual decoder omits scale
                    decoded,=self.protocol._parse_binary_values([metadata],b"\0"+timestamp_packet(microsecond))
                    expected=json.loads(mysql_preview.cell(decoded))
                    self.assertEqual(expected,base+canonical_suffix)
                    self.assertEqual(self.native_text(kind,scale,base+native_suffix),expected)

    def test_ordinary_and_unrecognized_text_unchanged(self):
        for kind,scale,value in (
            (self.types.DATE,0,"2026-12-25"),
            (self.types.TIME,3,"-01:02:03.123"),
            (self.types.NEWDECIMAL,3,"1234567890123456.120"),
            (self.types.VAR_STRING,3,"2026-12-25 08:30:45.123"),
            (self.types.DATETIME,3,"0000-00-00 00:00:00.000"),
            (self.types.DATETIME,3,"2026-02-30 08:30:45.123"),
            (self.types.TIMESTAMP,3,"2026-12-25 08:30:45.123+01:00"),
            (self.types.DATETIME,3,"2026-12-25 08:30:45.12"),
        ):
            with self.subTest(value=value,kind=kind):
                self.assertEqual(self.native_text(kind,scale,value),value)

    def test_actual_binary_decoder_decimal_boolean_unicode_and_null_controls(self):
        fields=[self.protocol.parse_column(column_packet(kind,dec,name)) for kind,dec,name in (
            (self.types.DATETIME,3,"moment"),(self.types.NEWDECIMAL,10,"amount"),
            (self.types.TINY,0,"flag"),(self.types.VAR_STRING,0,"note"),(self.types.LONG,0,"absent"))]
        row=(bytes([1<<6])+timestamp_packet(123000)+length_coded(b"1234567890123456.1234567890")
             + b"\1"+length_coded("Delivery café 📦".encode("utf-8")))
        values=self.protocol._parse_binary_values(fields,row)
        self.assertEqual([mysql_preview.cell(value) for value in values],[
            '"2026-12-25 08:30:45.123000"', "1234567890123456.1234567890","1",'"Delivery café 📦"',"null"])
        self.assertEqual(self.native_text(self.types.NEWDECIMAL,10,"1234567890123456.1234567890"),
                         "1234567890123456.1234567890")


if __name__=="__main__":
    unittest.main()
