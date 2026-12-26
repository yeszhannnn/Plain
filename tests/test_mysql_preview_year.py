"""Official pure Connector/Python binary decoder / result metadata controls.

No connection is made. Raw field/row bytes are deterministic protocol fixtures,
not live SQL results; only the decoder and metadata guard are exercised.
"""
import struct
import unittest
from plainc import mysql_preview


class MySQLYearResult(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from mysql.connector.constants import FieldType, FieldFlag
            from mysql.connector.protocol import MySQLProtocol
        except ImportError:
            raise unittest.SkipTest("Official Connector/Python unavailable")
        cls.types = FieldType
        cls.flags = FieldFlag
        cls.protocol = MySQLProtocol()

    def column(self, kind, name, *, charset=63, flags=0):
        names = (b"def", b"", b"", b"", name.encode("ascii"), b"")
        packet = (b"\0"*4 + b"".join(bytes([len(n)])+n for n in names)
                  + struct.pack("<BHIBHBxx", 12, charset, 4, kind, flags, 0))
        return self.protocol.parse_column(packet)

    def test_year_guard_before_binary_fetch(self):
        year = self.column(self.types.YEAR, "year", flags=self.flags.UNSIGNED)
        count = self.column(self.types.LONG, "count")
        # YEAR is a fixed two-byte integer in MySQL 8.0's binary prepared
        # result format. The reference preview rejects the metadata even
        # for an empty result or when a future row might contain SQL NULL.
        for columns in ([year], [year, count], [count, year]):
            with self.subTest(columns=columns):
                with self.assertRaisesRegex(mysql_preview.Error,
                    "MySQL YEAR results are not supported by the reference preview"):
                    mysql_preview.result_columns(columns)

    def test_ordinary_integer_decimal_unicode_and_null_unchanged(self):
        short = self.column(self.types.SHORT, "ordinary_short", flags=self.flags.UNSIGNED)
        count = self.column(self.types.LONG, "count")
        amount = self.column(self.types.NEWDECIMAL, "amount")
        note = self.column(self.types.VAR_STRING, "note", charset=255)
        absent = self.column(self.types.LONG, "absent")
        columns = [short, count, amount, note, absent]
        self.assertEqual(mysql_preview.result_columns(columns),
                         ("ordinary_short", "count", "amount", "note", "absent"))
        decimal = b"1234567890123456.1234567890"
        text = "Delivery café 📦".encode("utf-8")
        raw = (bytes([1 << 6]) + struct.pack("<Hi", 2026, 7)
               + bytes([len(decimal)]) + decimal + bytes([len(text)]) + text)
        values = self.protocol._parse_binary_values(columns, raw)
        self.assertEqual([mysql_preview.cell(value) for value in values],
            ["2026", "7", "1234567890123456.1234567890", '"Delivery café 📦"', "null"])


if __name__ == "__main__":
    unittest.main()
