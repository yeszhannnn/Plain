/* What an app remembers, kept in PostgreSQL, so that several copies of the app work on the same data:
 * remember everything in "postgresql://…".
 *
 * plain_app holds one row: the shared names (as JSON), the key of the form tokens, how many times something shared
 * changed (revision) and which of these changes open screens should hear of (live). plain_app_visitors holds a row
 * for each visitor. Lists the app keeps are tables of their own (pg_keep).
 *
 * A rule is one transaction. A rule that only reads, or changes only the visitor's own values, takes the app's lock
 * together with others; a rule that changes what is shared takes it alone, on every copy. Each copy has the shared
 * names in its own memory and reads them again only when the revision moved. */
#define PG_APP_LOCK "66229, 613"
static const PgOid app_text = 25, app_int8 = 20;
static _Thread_local int pg_app_alone;          /* this transaction may change what is shared */
static _Thread_local int pg_app_kept;           /* it wrote a kept list */
static int pg_app_old;                          /* another copy runs a newer version of the app */

int pl_shared_active(void) { return pg_app_target != NULL; }
int pl_shared_open(void) { return pg_app_conn != NULL; }

/* The transaction is still the one that holds the lock: a statement of the program's own didn't end it. */
static void pg_app_check(void) {
    if (!pg_app_conn || pg.transaction(pg_app_conn) != 2)      /* PQTRANS_INTRANS */
        pg_error(pg_app_conn, NULL, "A rule of an app whose memory is in this database is one transaction already: "
                                    "leave out BEGIN, COMMIT and ROLLBACK");
}

static void pg_app_run(const char *sql) { pg.clear(pg_exec(pg_app_conn, sql, 0, NULL, NULL)); }

void pl_shared_abort(void) {
    PGconn *conn = pg_app_conn;
    if (!conn) return;
    pg_app_conn = NULL;
    pg.finish(conn);            /* what it held and changed ends with it */
}

void pl_shared_begin(int alone) {
    if (pg_app_conn || !pg_app_target) pg_error(NULL, NULL, "Invalid shared app transaction");
    pg_app_conn = pg_open(pg_app_target);
    pg_app_alone = alone;
    pg_app_kept = 0;
    pg_app_run("BEGIN");
    pg_app_run("SELECT set_config('lock_timeout', '10s', true), set_config('statement_timeout', '30s', true), "
               "set_config('idle_in_transaction_session_timeout', '120s', true)");
    pg_app_run(alone ? "SELECT pg_advisory_xact_lock(" PG_APP_LOCK ")" : "SELECT pg_advisory_xact_lock_shared(" PG_APP_LOCK ")");
}

/* At the start of a copy. The transaction stays open while the program's first sentences run. */
void pl_shared_bootstrap(const char *database) {
    if (pg_app_target) pg_error(NULL, NULL, "An app remembers everything in one database");
    if (!pg_selected(nz(database)))
        pg_error(NULL, NULL, "The address to remember everything in must start with postgresql://");
    pg_app_target = pl_strdup(database);
    track_database(pg_app_target);
    pl_shared_begin(1);
    pg_app_run("CREATE TABLE IF NOT EXISTS plain_app (one boolean PRIMARY KEY DEFAULT true CHECK (one), shape text NOT NULL, "
               "revision bigint NOT NULL DEFAULT 1, live bigint NOT NULL DEFAULT 0, form_key text NOT NULL, names json NOT NULL)");
    pg_app_run("CREATE TABLE IF NOT EXISTS plain_app_visitors (id bigint PRIMARY KEY, names json NOT NULL)");
    pg_app_run("CREATE TABLE IF NOT EXISTS plain_app_jobs (job integer PRIMARY KEY, ran bigint NOT NULL)");
    PGresult *r = pg_exec(pg_app_conn, "SELECT to_regclass('plain_shared_app_v1') IS NOT NULL AND NOT EXISTS (SELECT 1 FROM plain_app)",
                          0, NULL, NULL);
    int before = !strcmp(pg.value(r, 0, 0), "t");
    pg.clear(r);
    if (before) {               /* the layout of the previews: one image with every visitor in it */
        pg_app_run("INSERT INTO plain_app_visitors (id, names) SELECT v.key::bigint, v.value::json "
                   "FROM plain_shared_app_v1, jsonb_each(image->'users') AS v");
        pg_app_run("INSERT INTO plain_app (shape, revision, live, form_key, names) "
                   "SELECT shape, revision + 1, live, csrf, (image->'globals')::json FROM plain_shared_app_v1");
    }
}

static int64_t pg_app_number(PGresult *r, int row, int col) {
    int64_t value;
    if (pg.is_null(r, row, col) || !pl_match_int(pg.value(r, row, col), &value) || value < 0)
        pg_error(pg_app_conn, r, "The app's memory in PostgreSQL is not readable");
    return value;
}

/* Where the app's memory is now. 0: nothing is remembered yet. */
int pl_shared_state(const char *shape, int64_t *revision, int64_t *live, char key[65], int start) {
    PGresult *r = pg_exec(pg_app_conn, "SELECT shape, revision, live, form_key FROM plain_app", 0, NULL, NULL);
    if (!pg.rows(r) && start) { pg.clear(r); return 0; }
    if (pg.rows(r) != 1 || strlen(pg.value(r, 0, 3)) != 64)
        pg_error(pg_app_conn, r, "The app's memory in PostgreSQL is not readable");
    int same = !strcmp(pg.value(r, 0, 0), shape);
    if (!same && !start) {
        pg_app_old = 1;
        pg_error(pg_app_conn, r, "Another copy of this app runs a newer version: stop this copy, or start it again with that version");
    }
    *revision = pg_app_number(r, 0, 1);
    *live = pg_app_number(r, 0, 2);
    memcpy(key, pg.value(r, 0, 3), 65);
    pg.clear(r);
    return same ? 1 : 2;
}

static char *pg_app_text(PGresult *r) {
    char *text = pg.rows(r) ? pl_strdup(pg.value(r, 0, 0)) : NULL;
    pg.clear(r);
    return text;
}

char *pl_shared_names(void) { return pg_app_text(pg_exec(pg_app_conn, "SELECT names FROM plain_app", 0, NULL, NULL)); }

/* The visitor's values as JSON, or NULL. A rule that may change them holds the row until it ends. */
char *pl_shared_visitor(long long id, int change) {
    char number[32];
    snprintf(number, sizeof number, "%lld", id);
    const char *args[] = {number};
    return pg_app_text(pg_exec(pg_app_conn, change ? "SELECT names FROM plain_app_visitors WHERE id = $1 FOR UPDATE"
                                                   : "SELECT names FROM plain_app_visitors WHERE id = $1", 1, &app_int8, args));
}

/* id: whose values these were when the rule began (a new visit gives them another one) */
void pl_shared_keep_visitor(long long was, long long id, const char *names) {
    char number[32];
    const char *args[] = {number, names};
    const PgOid oids[] = {app_int8, app_text};
    pg_app_check();
    if (was != id) {
        snprintf(number, sizeof number, "%lld", was);
        pg.clear(pg_exec(pg_app_conn, "DELETE FROM plain_app_visitors WHERE id = $1", 1, oids, args));
    }
    snprintf(number, sizeof number, "%lld", id);
    pg.clear(pg_exec(pg_app_conn, "INSERT INTO plain_app_visitors (id, names) VALUES ($1, $2::json) "
                                  "ON CONFLICT (id) DO UPDATE SET names = EXCLUDED.names", 2, oids, args));
}

/* names: the shared names as JSON, or NULL when they are as they were. Gives the new revision and live. */
void pl_shared_keep_names(const char *shape, const char *names, const char *key, int64_t *revision, int64_t *live, int notify) {
    pg_app_check();
    if (*revision < 0) {
        const PgOid oids[] = {app_text, app_text, app_text};
        const char *args[] = {shape, key, names};
        pg.clear(pg_exec(pg_app_conn, "INSERT INTO plain_app (shape, form_key, names) VALUES ($1, $2, $3::json)", 3, oids, args));
        *revision = 1;
        *live = 0;
        return;
    }
    if (!names && !pg_app_kept) return;
    const PgOid oids[] = {app_text, app_text, app_int8};
    const char *args[] = {shape, names, notify ? "1" : "0"};
    PGresult *r = pg_exec(pg_app_conn, "UPDATE plain_app SET shape = $1, names = coalesce($2::json, names), revision = revision + 1, "
                                       "live = live + $3 RETURNING revision, live", 3, oids, args);
    if (pg.rows(r) != 1) pg_error(pg_app_conn, r, "The app's memory in PostgreSQL is not readable");
    *revision = pg_app_number(r, 0, 0);
    *live = pg_app_number(r, 0, 1);
    pg.clear(r);
}

void pl_shared_commit(void) {
    pg_app_check();
    pg_app_run("COMMIT");
    PGconn *conn = pg_app_conn;
    pg_app_conn = NULL;
    pg_done(pg_app_target, conn, 1);
}

/* Work on a schedule is due on every copy at the same moment: the first copy to come does it. What the work did is
 * undone when it fails (pl_shared_job_failed), but not that its turn has come. */
int pl_shared_job(int job, int64_t due) {
    char numbers[2][32];
    snprintf(numbers[0], sizeof numbers[0], "%d", job);
    snprintf(numbers[1], sizeof numbers[1], "%lld", (long long)due);
    const PgOid oids[] = {app_int8, app_int8};
    const char *args[] = {numbers[0], numbers[1]};
    PGresult *r = pg_exec(pg_app_conn, "INSERT INTO plain_app_jobs AS j (job, ran) VALUES ($1, $2) ON CONFLICT (job) DO UPDATE "
                                       "SET ran = EXCLUDED.ran WHERE j.ran < EXCLUDED.ran RETURNING job", 2, oids, args);
    int mine = pg.rows(r) == 1;
    pg.clear(r);
    if (mine) pg_app_run("SAVEPOINT plain_job");
    return mine;
}

void pl_shared_job_failed(void) {
    PGconn *conn = pg_app_conn;
    if (!conn) return;
    int undone = 0;
    PGresult *r = pg.exec(conn, "ROLLBACK TO SAVEPOINT plain_job", 0, NULL, NULL, NULL, NULL, 0);
    if (pg_ok(r)) {
        pg.clear(r);
        r = pg.exec(conn, "COMMIT", 0, NULL, NULL, NULL, NULL, 0);
        undone = pg_ok(r);
    }
    if (r) pg.clear(r);
    pg_app_conn = NULL;
    if (undone) pg_done(pg_app_target, conn, 1);
    else pg.finish(conn);
}

/* Which change open screens should have heard of, or -1. */
int64_t pl_shared_live(const char *shape) {
    int64_t live = -1;
    PGconn *conn = pg_app_target ? pg_idle(pg_app_target) : NULL;
    if (!conn) return -1;
    PGresult *r = pg.exec(conn, "SELECT live, shape FROM plain_app", 0, NULL, NULL, NULL, NULL, 0);
    if (!pg_ok(r)) {
        if (r) pg.clear(r);
        pg.finish(conn);
        return -1;
    }
    if (pg.rows(r) == 1 && (pg.is_null(r, 0, 0) || !pl_match_int(pg.value(r, 0, 0), &live))) live = -1;
    pg_app_old = pg.rows(r) == 1 && strcmp(pg.value(r, 0, 1), shape) != 0;
    pg.clear(r);
    pg_done(pg_app_target, conn, 0);
    return live;
}

/* The lists the app keeps, as they were last read or written: a rule that leaves them alone writes nothing. */
typedef struct { char *table, *json; } AppKept;       /* from malloc: a long list is only text here */
static AppKept *app_kept;
static int app_nkept;

static AppKept *pg_app_list(const char *table) {
    for (int i = 0; i < app_nkept; i++) if (!strcmp(app_kept[i].table, table)) return &app_kept[i];
    AppKept *more = realloc(app_kept, (size_t)(app_nkept + 1) * sizeof *app_kept);
    char *name = strdup(table);
    if (more) app_kept = more;
    if (!more || !name) pg_error(NULL, NULL, "There is no memory left for a list the app keeps");
    app_kept[app_nkept] = (AppKept){name, NULL};
    return &app_kept[app_nkept++];
}

char *pl_shared_rows(const char *table) { return pg_rows(pg_app_target, table); }
void pl_shared_rows_are(const char *table, const char *json) {
    AppKept *k = pg_app_list(table);
    free(k->json);
    k->json = strdup(json);                     /* NULL is only "written again next time" */
}

static int64_t pg_app_keep(const char *table, const char *json) {
    const char *known = pg_app_list(table)->json;
    if (known && !strcmp(known, json)) return 0;
    pg_app_check();
    pg_keep(pg_app_target, table, json);
    pl_shared_rows_are(table, json);
    pg_app_kept = 1;
    return 0;
}
