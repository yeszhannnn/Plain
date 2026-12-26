# MySQL and MariaDB

A database address that begins with `mysql://` or `mariadb://` selects MySQL or MariaDB instead of a SQLite file. Everything
that takes a database takes such an address: queries, the lists an app keeps, and its accounts.

```plain
the app keeps notes in the database the setting "DATABASE_URL".
```

```plain
run the query "select id, body from notes where place > ?" on the setting "DATABASE_URL" with 3 and remember the rows as rows.
```

`the setting "DATABASE_URL"` reads the address from the environment when the program starts, so the password is never in the
program. An address without a password may be written in quotes.

The program loads the client library when it first needs it: `libmysqlclient` 8.0 or newer (`apt install libmysqlclient21`) or
MariaDB's (`apt install libmariadb3`, `brew install mariadb-connector-c`). Building needs neither the library nor its headers.
Checked with MySQL 8.0 and MariaDB 10.11, each through both libraries.

## The address

```
mysql://user:password@host:port/database?option=value&option=value
```

A character with a meaning of its own in an address is written with `%`: `@` is `%40`, `/` is `%2F`, `:` is `%3A`, `%` is `%25`.
The password can stay out of the address: the environment variable `MYSQL_PWD` is used when it has none. Options:

| Option | What it does |
|---|---|
| `ssl-mode=required` | never goes on without TLS; this is how every host but this computer works |
| `ssl-mode=verify_identity` | also checks the server's certificate and its name |
| `ssl-mode=disabled` | no TLS, for a private network you trust |
| `ssl-ca=/path/ca.pem` | the authority that signed the server's certificate, for `verify_identity` |
| `socket=/run/mysqld/mysqld.sock` | connects through a Unix socket |

TLS without `verify_identity` keeps others from reading the traffic, but doesn't prove whose server it is. Use
`verify_identity` for a server reached over the internet.

## Queries

Placeholders are `?`, as in SQLite, and values are always sent apart from the SQL. A query is one statement. Rows come back as
JSON:

| In the database | In JSON |
|---|---|
| whole numbers, `year`, `bit` | a number, all digits kept |
| `decimal` | a number with its digits as they are (`1234.5000`) |
| `float`, `double` | a number |
| text, `enum`, `set` | text |
| `date`, `datetime`, `timestamp`, `time` | text: `2026-12-26`, `2026-12-26 10:11:12`, `-25:00:01.500000` |
| `json` | the value itself in MySQL; text in MariaDB, which keeps JSON as text |
| `NULL`, `binary`, `varbinary`, `blob` | null |

An error is of the kind `database`, and says what the server said.

## An app's lists

Each list is one table named after it, with a row for each thing: its place (`_order`) and the thing as JSON (`_plain_row`). When
a screen or a tap ends, only the places that changed are written, in one statement. A field added to a kind needs no
migration. The tables are made by themselves; the user needs the right to create them. Read them with SQL:

```sql
select _plain_row->>'$.body' from notes order by _order;                   -- MySQL
select json_value(_plain_row, '$.body') from notes order by _order;        -- MariaDB
```

The app holds the list in memory and is its only writer: run one copy of it for one database. `the app declares a unique
index`, [pages of a big table](database-pages.md) and `plain migrate` are for SQLite.

## Connections

A program keeps the connections it opened and uses them again: up to 16 idle ones, for five minutes. Before a connection is
used again its session is reset, so a variable, a temporary table or an open transaction of one query never reaches another.
For the same reason a transaction can't span several queries. A connection the server has dropped is replaced by a new one.

## Checking it

```sh
python3 tests/mysql_native.py --rust compiler-rs/target/release/plain
```

starts a MySQL server of its own on a Unix socket and removes it afterwards. With `--server
"mysql://root@localhost/mysql?socket=/path"` it uses a throwaway server you name, and makes and removes its own databases there.
