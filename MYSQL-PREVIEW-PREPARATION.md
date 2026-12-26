# MySQL query preview preparation (not accepted)

This is an opt-in console query implementation for MySQL 8.0. It is not a
supported or accepted database driver. SQLite and PostgreSQL remain the default
backends. MySQL uses a positional-question-mark prepared statement and
`mysql:///database`, with a simple ASCII database identifier. No kept
collections, database pages, pooling, migrations or app health integration
are supported.

Native builds require the official flat MySQL 8.0 client headers and
libmysqlclient.so.21 on Linux. Set `PLAIN_MYSQL_PREVIEW=1` and
`PLAIN_MYSQL_INCLUDE` to the parent directory of `mysql/mysql.h`. The
same native compiler entries support this mode; unset or 0 leaves the stock
mode. Both frontends fingerprint the opt-in mode and header bytes, snapshot
them into the runtime cache, and compile the native adapter with that
snapshot. Missing or incompatible headers fail the build. The Python
reference interpreter uses optional official MySQL Connector/Python 9.5
with a prepared cursor in the same opt-in mode. An omitted required binding
is a database error, not a successful non-result statement. The reference
checks the fresh prepared cursor for the Connector/Python early-return
case (no columns, unknown affected-row count and an empty binding tuple).
A completed statement affecting zero rows and a result set with an
initial unknown row count are not rejected by this check.

For future authorized execution, provide the connection configuration
as environment variables (never as a URI password). Select exactly one
`PLAIN_MYSQL_HOST` and `PLAIN_MYSQL_CA` for certificate/hostname-verified
TCP, or `PLAIN_MYSQL_SOCKET` for an explicit local Unix socket. Supply
`PLAIN_MYSQL_USER`; optionally set `PLAIN_MYSQL_PASSWORD` and, for TCP
only, `PLAIN_MYSQL_PORT` (default 3306). There is no transport fallback
and no default option-file credential reading. The connection requests
utf8mb4, five-second connection/read/write timeouts, no LOCAL INFILE and
autocommit. Never log the environment. Connection errors use generic text;
statement errors report the SQLSTATE and code without the query or values.

Native integer and real parameters use the driver's corresponding types.
Monetary parameters use exact fixed-scale text. Numeric result columns
are validated JSON number lexemes; reference Decimal rendering keeps exact
digits and scale without conversion to binary floating point. SQL NULL
becomes JSON null. Binary columns are represented as null. For valid
DATETIME and TIMESTAMP text, the native preview uses the reference
datetime spelling: omit an all-zero fractional part or write six digits
when it is nonzero. The MySQL 8.0 client string conversion otherwise uses
the column's declared precision, which Connector/Python's decoded value
does not expose in its column description. This is a representation-only
normalization of valid values, not full temporal acceptance. TIME (including
negative values), zero/invalid dates and other types are not covered by
acceptance.

Signed TIME results have a specific unresolved reference-driver limitation.
The pinned Connector/Python 9.5 pure prepared-result decoder applies the
negative flag to the day count but not to the hours, minutes, seconds and
microseconds. Raw binary decoder controls show a negative subday value
becoming positive and a negative 25-hour value becoming negative 23 hours.
After conversion to a Python timedelta the original sign is no longer
recoverable in the general case. The public prepared cursor does not offer a
raw-prepared mode and the binary decoder does not use the custom text
converter for TIME. Do not depend on the reference preview for signed TIME
when correctness matters. An application requiring it should stop until the
driver is validated; selecting an explicit textual representation in the
authored SQL is a separate, server-verified workaround, not an automatic
driver rewrite.

Read-only inspection of the official 9.5 C-extension source and local
conversion controls on its verified wheel show correct negation for both
examples, with positive and zero controls unchanged. That C helper is not
a public Python decoding API. It does not justify switching the reference
backend globally: connected prepared-query, error, TLS, binding and row
conversion parity must be established before such a change. The existing
pure backend and positive TIME behavior have not been changed. No TIME
query or server-result acceptance has been performed. These observations
are from Connector/Python 9.5.0 (
https://github.com/mysql/mysql-connector-python/tree/9.5.0/mysql-connector-python
) and isolated local conversion controls, not a live MySQL result.

The pinned pure Connector/Python 9.5.0 binary prepared-result decoder also
omits YEAR from its fixed-width integer types. MySQL 8.0's client source
handles YEAR as a two-byte integer. In isolated decoder controls, the
pure decoder misreads YEAR as length-coded bytes; YEAR 0 followed by an
integer 7 can be decoded as bytes and integer 1792. The reference preview
now rejects a YEAR result column using the public cursor description
before row iteration, including an empty result or a nullable YEAR column.
The restriction applies to the pure reference preview until a supported
decoder is validated, and does not affect ordinary integer or NULL results.
The native preview's numeric YEAR handling is unchanged; live SQL parity
is unverified. Selecting an explicit verified SQL cast is not performed
implicitly by the driver.

Queries are not pooled; a failed conversion
does not roll back a statement that already executed under autocommit.

No database SQL has been run in the development environment. Acceptance
requires a disposable, authorized MySQL 8 server: use actual Plain queries
in the reference interpreter and both native compiler paths to insert
Unicode, integer, exact DECIMAL and NULL values, compare results and exact
SUM(DECIMAL), verify constraint violations are kind database, and confirm
data survives reconnect. Verify native and reference encoding parity and
cleanup on execution/fetch errors, then rerun existing SQLite/PostgreSQL
acceptance tests. The local contract tests deliberately do not connect to
a database and do not substitute for those checks. With verified local official MySQL headers, client library and Connector/Python available, set the test-only include and library directories using `PLAIN_MYSQL_TEST_INCLUDE` and `PLAIN_MYSQL_TEST_LIB`; run `python3 -m unittest discover -s tests -p "test_mysql_preview*.py" -v`. The CLI control clears the connection configuration and never attempts a connection.
