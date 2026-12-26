"""Opt-in reference backend using the official Connector/Python prepared cursor.

The source preview is deliberately independent of the native libmysqlclient
ABI. Neither backend performs string interpolation of SQL parameters.
"""
import datetime
from decimal import Decimal
import json
import math
import os
import re

class Error(Exception):
    pass

def failure(reason, error=None):
    """Match the native driver's redacted database error shape."""
    code = getattr(error, "errno", 0) or 0
    code = code if isinstance(code, int) and 0 <= code <= 0xffffffff else 0
    state = getattr(error, "sqlstate", "") or ""
    if not isinstance(state, str) or not re.fullmatch(r"[A-Z0-9]{5}", state):
        state = ""
    return Error(f"The database said: {reason} (MySQL {code}, {state}).")

def database_name(db):
    if not re.fullmatch(r"mysql:///[A-Za-z0-9_]{1,64}", db, re.ASCII):
        raise failure("Use mysql:///database with an ASCII database identifier")
    return db[9:]

def configuration():
    host, socket = os.environ.get("PLAIN_MYSQL_HOST"), os.environ.get("PLAIN_MYSQL_SOCKET")
    user, password = os.environ.get("PLAIN_MYSQL_USER"), os.environ.get("PLAIN_MYSQL_PASSWORD", "")
    ca, port = os.environ.get("PLAIN_MYSQL_CA"), os.environ.get("PLAIN_MYSQL_PORT")
    if bool(host) == bool(socket) or not user or (host and not ca) or (socket and port):
        raise failure("Configure one MySQL host with CA or local socket and a user")
    if port:
        if not re.fullmatch(r"[0-9]+", port, re.ASCII) or len(port)>5 or not 1 <= int(port) <= 65535:
            raise failure("Invalid MySQL port")
    cfg = dict(user=user,password=password,charset="utf8mb4",autocommit=True,
               connection_timeout=5,read_timeout=5,write_timeout=5,
               allow_local_infile=False, use_pure=True)
    if host:
        cfg.update(host=host,port=int(port) if port else 3306,ssl_ca=ca,
                   ssl_verify_cert=True,ssl_verify_identity=True,ssl_disabled=False)
    else:
        cfg.update(unix_socket=socket,ssl_disabled=True)
    return cfg

def param(value, kind, digits=0):
    if kind.startswith("Money:"):
        # Exactly the same fixed-scale text sent by the native driver.
        mag = abs(value)
        scale = 10 ** digits
        sign = "-" if value < 0 else ""
        return f"{sign}{mag // scale}.{mag % scale:0{digits}d}" if digits else f"{sign}{mag}"
    return int(value) if kind == "Bool" else value

def quote(value):
    return json.dumps(value,ensure_ascii=False)

def cell(value):
    if value is None or isinstance(value,(bytes,bytearray,memoryview)):
        return "null"
    if isinstance(value,Decimal):
        return format(value,"f") if value.is_finite() else "null"
    if isinstance(value,int):
        return str(int(value))
    if isinstance(value,float):
        return repr(value) if math.isfinite(value) else "null"
    if isinstance(value, datetime.datetime):
        value = value.isoformat(sep=" ")
    elif isinstance(value,(datetime.date,datetime.time)):
        value = value.isoformat()
    elif isinstance(value,datetime.timedelta):
        microseconds = value // datetime.timedelta(microseconds=1)
        sign = "-" if microseconds < 0 else ""
        seconds, fraction = divmod(abs(microseconds),1000000)
        hours, seconds = divmod(seconds,3600)
        minutes, seconds = divmod(seconds,60)
        value = f"{sign}{hours:02}:{minutes:02}:{seconds:02}"
        if fraction:
            value += f".{fraction:06}"
    if not isinstance(value,str):
        raise failure("MySQL result type is not supported")
    if len(value.encode("utf-8")) > 16 * 1024 * 1024:
        raise failure("MySQL column exceeds preview size limit")
    if "\0" in value:
        raise failure("Embedded NUL cannot be represented as Plain Text")
    return quote(value)

def result_columns(description):
    from mysql.connector.constants import FieldType
    # The pure 9.5 prepared binary decoder treats the two-byte YEAR field
    # as length-coded text/bytes. It can silently consume bytes belonging
    # to the next column. Reject by the public metadata before fetching.
    if any(column[1] == FieldType.YEAR for column in description):
        raise failure("MySQL YEAR results are not supported by the reference preview")
    return tuple(column[0] for column in description)

def query(db, sql, parameters):
    if os.environ.get("PLAIN_MYSQL_PREVIEW","0") != "1":
        raise Error("MySQL preview requires PLAIN_MYSQL_PREVIEW=1.")
    name = database_name(db)  # refuse credentials in a URI before reading the environment
    try:
        import mysql.connector as connector
    except ImportError:
        raise failure("MySQL Connector/Python is unavailable") from None
    cfg = configuration()
    conn = None
    cursor = None
    try:
        try:
            conn = connector.connect(database=name,**cfg)
        except Exception:
            raise failure("Could not connect to MySQL") from None
        try:
            cursor = conn.cursor(prepared=True)
            bound = tuple(parameters)
            cursor.execute(sql, bound)
            if not cursor.with_rows:
                # Connector/Python's prepared cursor returns early (without
                # executing) when the server requires bindings but the tuple
                # is empty. On a fresh cursor that boundary is rowcount -1
                # with no result columns. A completed non-result statement
                # has a nonnegative affected-row count, including zero.
                if not bound and cursor.rowcount == -1:
                    raise failure("Incorrect number of MySQL parameters")
                return "[]"
            cols = result_columns(cursor.description)
            out = []
            # Iterate (not fetchall) so no additional full native result buffer.
            for row in cursor:
                out.append("{" + ", ".join(quote(k)+": "+cell(v) for k,v in zip(cols,row)) + "}")
            return "[" + ", ".join(out) + "]"
        except Error:
            raise
        except connector.Error as err:
            raise failure("Could not execute MySQL statement",err) from None
        except Exception:
            raise failure("Could not execute MySQL statement") from None
    finally:
        try:
            if cursor is not None:
                cursor.close()
        except Exception:
            pass
        finally:
            try:
                if conn is not None:
                    conn.close()
            except Exception:
                pass
