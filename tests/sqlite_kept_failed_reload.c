#include <assert.h>
#include <setjmp.h>
#include <sys/stat.h>
#include <unistd.h>
#include "db.c"
extern void pl_init(int, char **);
extern char *pl_error_kind(void);

static int (*real_step)(sqlite3_stmt *);
static int step_count;
static int fail_during_scan(sqlite3_stmt *st) {
    if (++step_count == 3) return 10; /* SQLITE_IOERR from SQLite public result codes. */
    return real_step(st);
}

int main(int argc, char **argv) {
    assert(argc == 3);
    pl_init(argc, argv);
    const char *file = argv[1], *backup = argv[2];
    pl_db_query(file, "CREATE TABLE items (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)", NULL, "");
    pl_db_query(file, "INSERT INTO items VALUES (41, 1, 'old')", NULL, "");
    char *loaded = pl_db_rows(file, "items");
    assert(!pl_db_keep(file, "items", loaded));
    assert(rename(file, backup) == 0 && mkdir(file, 0700) == 0);
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_rows(file, "items");
        fprintf(stderr, "expected reload failure\n");
        return 2;
    }
    assert(!strcmp(pl_error_kind(), "database"));
    assert(rmdir(file) == 0 && rename(backup, file) == 0);
    assert(!pl_db_keep(file, "items", "[{\"name\": \"new\"}]"));
    const char *rows = pl_db_query(file, "SELECT _id,name FROM items ORDER BY _id", NULL, "");
    if (strcmp(rows, "[{\"_id\": 41, \"name\": \"new\"}]")) {
        fprintf(stderr, "cached identity lost after reload failure: %s\n", rows);
        return 1;
    }
    /* A failure after the first actual row must not publish a partial set. */
    pl_db_query(file, "INSERT INTO items VALUES (42, 2, 'second')", NULL, "");
    loaded = pl_db_rows(file, "items");
    assert(!pl_db_keep(file, "items", loaded));
    real_step = pl_sqlite.step;
    step_count = 0;
    pl_sqlite.step = fail_during_scan;
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_rows(file, "items");
        fprintf(stderr, "expected scan failure\n");
        return 2;
    }
    pl_sqlite.step = real_step;
    assert(step_count == 3 && !strcmp(pl_error_kind(), "database"));
    assert(!pl_db_keep(file, "items", "[{\"name\":\"newer\"},{\"name\":\"second changed\"}]"));
    rows = pl_db_query(file, "SELECT _id,name FROM items ORDER BY _id", NULL, "");
    assert(!strcmp(rows, "[{\"_id\": 41, \"name\": \"newer\"}, {\"_id\": 42, \"name\": \"second changed\"}]"));
    puts("failed reload preserved identity");
}
