"""MySQL and MariaDB through their own client library (ctypes), the same as runtime/mysql.h: the same addresses, values,
messages and tables."""
from contextlib import contextmanager
import ctypes as c
from functools import lru_cache
import json
import os
import re
import struct
import sys
from urllib.parse import unquote_to_bytes

from .postgres import JSON_NUMBER, Error, param as pg_param

MISSING = ("This program reaches MySQL, which needs its client library, and this computer doesn't have it. "
           "Install it (on Ubuntu or Debian: sudo apt install libmariadb3)")
ADDRESS = ("Write the address like mysql://user@host/database, with ssl-mode (disabled, required or verify_identity), ssl-ca and "
           "socket after a ? if they are needed")
LIBRARIES = ("libmysqlclient.so.24", "libmysqlclient.so.21", "libmariadb.so.3", "libmysqlclient.so", "libmysqlclient.24.dylib",
             "libmysqlclient.dylib", "libmariadb.3.dylib", "/opt/homebrew/opt/mysql-client/lib/libmysqlclient.dylib",
             "/opt/homebrew/opt/mariadb-connector-c/lib/libmariadb.dylib")
FLOAT, DOUBLE, LONGLONG, DATE, TIME, DATETIME, YEAR, BIT, JSON, DECIMAL, BLOB, STRING = 4, 5, 8, 10, 11, 12, 13, 16, 245, 246, 252, 254


class Field(c.Structure):
    _fields_ = [(n, c.c_char_p) for n in ("name", "org_name", "table", "org_table", "db", "catalog", "default")] + \
        [("length", c.c_ulong), ("max_length", c.c_ulong)] + \
        [(n, c.c_uint) for n in ("name_length", "org_name_length", "table_length", "org_table_length", "db_length",
                                 "catalog_length", "def_length", "flags", "decimals", "charset")] + \
        [("type", c.c_int), ("extension", c.c_void_p)]


class Bind(c.Structure):
    _fields_ = [("length", c.POINTER(c.c_ulong)), ("is_null", c.c_void_p), ("buffer", c.c_void_p), ("error", c.c_void_p),
                ("row", c.c_void_p), ("store", c.c_void_p), ("fetch", c.c_void_p), ("skip", c.c_void_p),
                ("buffer_length", c.c_ulong), ("offset", c.c_ulong), ("length_value", c.c_ulong), ("number", c.c_uint),
                ("pack_length", c.c_uint), ("type", c.c_int), ("error_value", c.c_byte), ("is_unsigned", c.c_byte),
                ("long_data", c.c_byte), ("null_value", c.c_byte), ("extension", c.c_void_p)]


def selected(db):
    return db.startswith(("mysql://", "mariadb://"))


@lru_cache(maxsize=1)
def library():
    text, ptr, number, size = c.c_char_p, c.c_void_p, c.c_int, c.c_ulong
    for name in LIBRARIES:
        try:
            lib = c.CDLL(name)
            break
        except OSError:
            continue
    else:
        raise Error(MISSING)
    try:
        for name, result, args in (
                ("server_init", number, (number, ptr, ptr)), ("get_client_version", size, ()), ("init", ptr, (ptr,)),
                ("options", number, (ptr, number, ptr)),
                ("real_connect", ptr, (ptr, text, text, text, text, c.c_uint, text, size)), ("close", None, (ptr,)),
                ("error", text, (ptr,)), ("query", number, (ptr, text)), ("ping", number, (ptr,)), ("stmt_init", ptr, (ptr,)),
                ("stmt_prepare", number, (ptr, text, size)), ("stmt_param_count", size, (ptr,)),
                ("stmt_bind_param", c.c_byte, (ptr, ptr)), ("stmt_execute", number, (ptr,)), ("stmt_result_metadata", ptr, (ptr,)),
                ("stmt_bind_result", c.c_byte, (ptr, ptr)), ("stmt_store_result", number, (ptr,)), ("stmt_fetch", number, (ptr,)),
                ("stmt_fetch_column", number, (ptr, ptr, c.c_uint, size)), ("stmt_close", c.c_byte, (ptr,)),
                ("stmt_error", text, (ptr,)), ("stmt_errno", c.c_uint, (ptr,)), ("num_fields", c.c_uint, (ptr,)),
                ("fetch_fields", c.POINTER(Field), (ptr,)), ("free_result", None, (ptr,)), ("get_ssl_cipher", text, (ptr,))):
            fn = getattr(lib, "mysql_" + name)
            fn.restype, fn.argtypes = result, args
    except AttributeError:
        raise Error(MISSING) from None
    version = lib.mysql_get_client_version()
    lib.maria = version >= 100000 or version < 50000
    if not lib.maria and version < 80000 or lib.mysql_server_init(0, None, None):
        raise Error(MISSING)
    return lib


def said(raw):
    return (raw or b"").decode(errors="replace")


def address(db):
    """mysql://user:password@host:3306/database?ssl-mode=required&ssl-ca=ca.pem&socket=/run/mysqld/mysqld.sock"""
    found = re.fullmatch(r"(?:mysql|mariadb)://(?:([^/?]*)@)?(?:\[([^/?\]]*)\]|([^/?:@]*))(?::([0-9]+))?(?:/([^?]*))?(?:\?(.*))?", db, re.S)
    if not found or "\0" in db:
        raise Error(ADDRESS)
    who, six, host, port, name, query = found.groups()
    out = {"user": None, "password": os.environb.get(b"MYSQL_PWD"), "host": unquote_to_bytes(six if six is not None else host),
           "port": int(port or 0), "name": unquote_to_bytes(name or ""), "socket": None, "ca": None, "mode": ""}
    if port is not None and not 1 <= out["port"] <= 65535 or not out["name"]:
        raise Error(ADDRESS)
    if who is not None:
        user, colon, password = who.partition(":")
        out["user"] = unquote_to_bytes(user)
        if colon:
            out["password"] = unquote_to_bytes(password)
    for part in query.split("&") if query else ():
        key, eq, value = part.partition("=")
        key = {"ssl-mode": "mode", "ssl_mode": "mode", "ssl-ca": "ca", "ssl_ca": "ca", "socket": "socket"}.get(key)
        if not eq or not key:
            raise Error(ADDRESS)
        out[key] = unquote_to_bytes(value)
    if out["mode"]:
        out["mode"] = out["mode"].decode(errors="replace").lower()
        if out["mode"] not in ("disabled", "required", "verify_identity"):
            raise Error(ADDRESS)
    out["here"] = bool(out["socket"]) or out["host"] in (b"", b"localhost", b"127.0.0.1", b"::1")
    if not out["mode"] and not out["here"]:
        out["mode"] = "required"
    return out


@contextmanager
def connection(db):
    lib = library()
    to = address(db)
    conn = lib.mysql_init(None)
    try:
        def option(number, value):
            lib.mysql_options(conn, number, c.cast(value, c.c_void_p) if isinstance(value, c.c_char_p) else c.byref(value))
        yes = c.c_byte(1)
        option(0, c.c_uint(5))                              # to connect, in seconds
        option(7, c.c_char_p(b"utf8mb4"))
        option(3, c.c_char_p(b"SET NAMES utf8mb4"))         # MariaDB doesn't know what MySQL's library asks
        option(8, c.c_uint(0))                              # a server can't ask for this computer's files
        if to["ca"]:
            option(27 if lib.maria else 21, c.c_char_p(to["ca"]))
        if lib.maria:
            if to["mode"] in ("required", "verify_identity"):
                option(38, yes)
            if to["mode"] == "verify_identity":
                option(21, yes)
        else:
            option(35, c.c_int({"disabled": 1, "verify_identity": 5, "required": 3}.get(to["mode"], 2)))
            if to["here"]:
                option(36, yes)
        if not lib.mysql_real_connect(conn, to["host"] or None, to["user"], to["password"], to["name"], to["port"], to["socket"], 0):
            raise Error("Could not connect to MySQL: " + said(lib.mysql_error(conn)))
        if to["mode"] in ("required", "verify_identity") and not lib.mysql_get_ssl_cipher(conn):
            # MariaDB's library goes on without TLS if the server has none
            raise Error("Could not connect to MySQL: the server doesn't offer TLS, and the address needs it")
        yield lib, conn
    finally:
        lib.mysql_close(conn)


def fetched_as(field):
    kind = field.type
    return LONGLONG if kind in (1, 2, 3, 8, 9, YEAR) else kind if kind in (FLOAT, DOUBLE, DATE, TIME) else \
        DATETIME if kind in (7, 12) else BLOB if kind == BIT else STRING


def moment(raw, kind):
    year, month, day, hour, minute, second, micro, negative = struct.unpack_from("=6I Q ?" if sys.maxsize > 2 ** 32 else "=6IL?", raw)
    part = f".{micro:06d}" if micro else ""
    if kind == TIME:
        return f"{'-' if negative else ''}{day * 24 + hour:02d}:{minute:02d}:{second:02d}{part}"
    if kind == DATE:
        return f"{year:04d}-{month:02d}-{day:02d}"
    return f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d}:{second:02d}{part}"


def value(lib, st, field, raw, length, column):
    quote = lambda text: json.dumps(text, ensure_ascii=False)
    kind = fetched_as(field)
    if kind == LONGLONG:
        return str(int.from_bytes(raw[:8], sys.byteorder, signed=not field.flags & 32))
    if kind == FLOAT:
        x = struct.unpack_from("f", raw)[0]
        text = next((t for t in (f"{x:.{d}g}" for d in range(6, 9)) if struct.unpack("f", struct.pack("f", float(t)))[0] == x), f"{x:.9g}")
        return json.dumps(float(text))
    if kind == DOUBLE:
        return json.dumps(struct.unpack_from("d", raw)[0])
    if kind in (DATE, TIME, DATETIME):
        return quote(moment(raw, kind))
    if kind == BLOB:
        return str(int.from_bytes(raw[:length], "big"))
    exact = field.type in (0, DECIMAL)
    if not exact and field.type != JSON and field.charset == 63:       # bytes, as from SQLite
        return "null"
    text = column_text(lib, st, column, length)
    return text if field.type == JSON or exact and JSON_NUMBER.fullmatch(text) else quote(text)


def column_text(lib, st, column, length):
    buffer = c.create_string_buffer(length + 1)
    size = c.c_ulong(0)
    bind = Bind(length=c.pointer(size), buffer=c.addressof(buffer), buffer_length=length + 1, type=STRING)
    if length and lib.mysql_stmt_fetch_column(st, c.byref(bind), column, 0):
        raise Error("MySQL could not read a value")
    return buffer.raw[:length].decode(errors="replace")


@contextmanager
def statement(conn, sql, params=()):
    """A statement that ran, with its values: (type, value)."""
    lib, db = conn
    if "\0" in sql or any(isinstance(v, str) and "\0" in v for _, v in params):
        raise Error("MySQL text cannot contain NUL")
    st = lib.mysql_stmt_init(db)
    try:
        def ok(failed):
            if failed:
                raise Error(said(lib.mysql_stmt_error(st)), lib.mysql_stmt_errno(st))
        raw = sql.encode()
        ok(lib.mysql_stmt_prepare(st, raw, len(raw)))
        count = lib.mysql_stmt_param_count(st)
        if count != len(params):
            raise Error(f"The statement has {count} question marks and {len(params)} values")
        binds, kept = (Bind * max(len(params), 1))(), []
        for bind, (kind, v) in zip(binds, params):
            v = v.encode() if isinstance(v, str) else v
            kept.append(c.create_string_buffer(v, len(v) + 1) if isinstance(v, bytes) else c.c_double(v) if kind == DOUBLE else c.c_int64(v))
            bind.type, bind.buffer = kind, c.addressof(kept[-1])
            if isinstance(v, bytes):
                bind.buffer_length = bind.length_value = len(v)
        ok(params and lib.mysql_stmt_bind_param(st, binds) or lib.mysql_stmt_execute(st))
        yield st, ok
    finally:
        lib.mysql_stmt_close(st)


def query(db, sql, params):
    try:
        return prepared_query(db, sql, params)
    except Error as err:
        if err.args[1:] != (1295,) or params:
            raise
    with connection(db) as (lib, conn):         # MySQL runs it only as it is (create trigger)
        if lib.mysql_query(conn, sql.encode()):
            raise Error(said(lib.mysql_error(conn)))
        return "[]"


def prepared_query(db, sql, params):
    with connection(db) as conn, statement(conn, sql, params) as (st, ok):
        lib = conn[0]
        meta = lib.mysql_stmt_result_metadata(st)
        if not meta:
            return "[]"
        try:
            n, fields = lib.mysql_num_fields(meta), lib.mysql_fetch_fields(meta)
            binds, values, lengths, nulls = (Bind * n)(), [c.create_string_buffer(48) for _ in range(n)], (c.c_ulong * n)(), (c.c_byte * n)()
            for i in range(n):
                binds[i].type, binds[i].buffer = fetched_as(fields[i]), c.addressof(values[i])
                binds[i].buffer_length = 0 if binds[i].type == STRING else 48
                binds[i].is_unsigned = bool(fields[i].flags & 32)
                binds[i].length = c.cast(c.byref(lengths, i * c.sizeof(c.c_ulong)), c.POINTER(c.c_ulong))
                binds[i].is_null = c.addressof(nulls) + i
            ok(lib.mysql_stmt_bind_result(st, binds) or lib.mysql_stmt_store_result(st))
            names = [json.dumps(fields[i].name.decode(errors="replace"), ensure_ascii=False) for i in range(n)]
            rows = []
            while (state := lib.mysql_stmt_fetch(st)) in (0, 101):          # 101: a text is longer than 0 letters
                rows.append("{" + ", ".join(names[i] + ": " + ("null" if nulls[i] else value(
                    lib, st, fields[i], values[i].raw, lengths[i], i)) for i in range(n)) + "}")
            ok(state != 100)
            return "[" + ", ".join(rows) + "]"
        finally:
            lib.mysql_free_result(meta)


def param(v, kind, digits=0):
    if kind == "Text":
        return STRING, v
    if kind == "Float":
        return DOUBLE, v
    if kind.startswith("Money:"):
        return DECIMAL, pg_param(v, kind, digits)[1]
    return LONGLONG, int(v)


# ── lists an app keeps: a row of JSON for each thing, like in PostgreSQL ──

def identifier(table):
    if not 1 <= len(table) <= 64 or "\0" in table:
        raise Error("A MySQL collection name must be 1 to 64 letters")
    return "`" + table.replace("`", "``") + "`"


def rows(db, table):
    target = identifier(table)
    try:
        with connection(db) as conn, statement(conn, f"SELECT _plain_row FROM {target} ORDER BY _order") as (st, ok):
            lib, out = conn[0], []
            length, null, none = c.c_ulong(0), c.c_byte(0), c.create_string_buffer(1)
            bind = Bind(length=c.pointer(length), is_null=c.addressof(null), buffer=c.addressof(none), type=STRING)
            ok(lib.mysql_stmt_bind_result(st, c.byref(bind)) or lib.mysql_stmt_store_result(st))
            while (state := lib.mysql_stmt_fetch(st)) in (0, 101):
                if null.value or not length.value:
                    raise Error("Invalid MySQL collection row")
                out.append(column_text(lib, st, 0, length.value))
            ok(state != 100)
            return "[" + ", ".join(out) + "]"
    except Error as err:
        if err.args[1:] == (1146,):                         # no such table: a new list
            return ""
        raise


def keep(db, table, text):
    target = identifier(table)
    with connection(db) as conn:
        lib, open_ = conn

        def run(sql):
            if lib.mysql_query(open_, sql.encode()):
                raise Error(said(lib.mysql_error(open_)))
        for again in (False, True):
            run("START TRANSACTION")
            try:
                with statement(conn, f"DELETE FROM {target} WHERE _order > JSON_LENGTH(?)", [(STRING, text)]):
                    pass
            except Error as err:
                if err.args[1:] != (1146,) or again:
                    raise
                run("ROLLBACK")
                run(f"CREATE TABLE IF NOT EXISTS {target} (_order bigint PRIMARY KEY, _plain_row json NOT NULL) CHARACTER SET utf8mb4")
                continue
            with statement(conn, f"INSERT INTO {target} (_order, _plain_row) SELECT place, thing FROM JSON_TABLE(?, '$[*]' COLUMNS "
                                 "(place FOR ORDINALITY, thing JSON PATH '$')) AS incoming "
                                 "ON DUPLICATE KEY UPDATE _plain_row = incoming.thing", [(STRING, text)]):
                pass
            run("COMMIT")
            return 0


def healthy(db):
    try:
        with connection(db) as (lib, conn):
            return not lib.mysql_ping(conn)
    except Error:
        return False
