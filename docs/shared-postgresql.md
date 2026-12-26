# Several copies of one app

Run the same app on several computers, or several times on one, and let every copy work on the same data. The app
remembers everything in PostgreSQL instead of a file:

```plain
the app keeps orders in the database the setting "DATABASE_URL".
remember everything in the setting "DATABASE_URL".
```

Set `DATABASE_URL` to an address like `postgresql://app@db.internal/shop` in the environment of each copy. A written
address (`"postgresql:///shop"`) works too; keep passwords out of the program. Put a load balancer in front of the
copies. A visitor may reach another copy with every request: nothing has to be sticky.

## What is shared

- The names the app shares (`set checks to 0.` outside screens), the accounts and the lists it keeps.
- `their …`: a visitor's own values follow them to every copy, with their sign-in. Signing out ends the visit everywhere.
- Open screens: a change made on one copy reaches the screens open on the others within about a second.
- Work on a schedule runs once, on whichever copy comes first. `every 5 minutes` is at :00, :05, :10 … by the clock.

## How rules run

A rule is one transaction. When it fails, nothing of it stays: neither the shared names, nor the visitor's values, nor
the rows its own queries wrote in this database.

Rules that only show things, or change only `their …`, run at the same time on all copies. A rule that changes
what is shared runs alone on all of them, so keep such rules short: fetch pages and send emails
in the background or on a schedule rather than while holding everyone up. A rule waits up to 10 seconds
for its turn and a query may take 30 seconds.

The program's own queries on this database are part of the rule, so leave out `BEGIN`, `COMMIT` and `ROLLBACK`. Queries
on another database, files and pages from the network are not undone.

Lists the app keeps have to be in the same database: the compiler says so if one is not. Uploads need
[S3 storage](s3-uploads.md), because a folder is on one computer.

## A new version

Start copies of the new version while the old ones run. A new version reads what is there: a name or a field it no
longer has is left out, a new one begins with the value the program gives it. From then on the old copies refuse to
work and `/health` answers 503, so the load balancer leaves them; stop them. Don't start an old version again
after that: it would drop what only the new one knows.

## In the database

`plain_app` holds the shared names in one row, `plain_app_visitors` a row for each visitor and `plain_app_jobs` when
scheduled work ran last. Each kept list is a table of its own. Other programs may read these tables. Don't change them
while the app runs: the copies would not notice. Use one database for each app. It holds sessions, password hashes and
the key of the form tokens, so give only the app access to it.

Limits on requests and on sign-in attempts are counted by each copy. With many copies, limit requests in the load
balancer too. [WebSocket rooms](websocket-rooms.md) join only visitors of the same copy.

`plain build` makes such an app; `plain run` with the Python reference compiler does not run it.

## Check it

    python3 tests/postgresql_multi_instance.py --pg-bin /path/to/pgsql/bin --rust /path/to/plain

starts a PostgreSQL server of its own and two copies of two apps.
