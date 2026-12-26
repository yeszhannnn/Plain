#include <assert.h>
#include <setjmp.h>
#include "db.c"
extern void pl_init(int, char **);
extern char *pl_error_kind(void);

int main(int argc, char **argv) {
    assert(argc == 2);
    pl_init(argc, argv);
    const char *file = argv[1];
    pl_db_query(file, "CREATE TABLE items (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)", NULL, "");
    pl_db_query(file, "INSERT INTO items VALUES (41, 1, 'old')", NULL, "");
    assert(!pl_db_keep(file, "items", pl_db_rows(file, "items")));
    const char *operations[] = {
        "CREATE TRIGGER stopper BEFORE UPDATE ON items BEGIN SELECT RAISE(IGNORE); END",
        "CREATE TRIGGER stopper BEFORE INSERT ON items BEGIN SELECT RAISE(IGNORE); END",
        "CREATE TRIGGER stopper BEFORE DELETE ON items BEGIN SELECT RAISE(IGNORE); END"
    };
    const char *before[] = {
        "[{\"_id\": 41, \"name\": \"old\"}]",
        "[{\"_id\": 41, \"name\": \"new\"}]",
        "[{\"_id\": 41, \"name\": \"new\"}, {\"_id\": 42, \"name\": \"extra\"}]"
    };
    const char *next[] = {
        "[{\"name\": \"new\"}]",
        "[{\"name\": \"new\"}, {\"name\": \"extra\"}]",
        "[{\"name\": \"new\"}]"
    };
    const char *expected[] = {before[1], before[2], before[1]};
    for (int i = 0; i < 3; i++) {
        pl_db_query(file, operations[i], NULL, "");
        if (!setjmp(*(jmp_buf *)pl_try_push())) {
            pl_db_keep(file, "items", next[i]);
            fprintf(stderr, "ignored write %d was reported as success\n", i);
            return 1;
        }
        assert(!strcmp(pl_error_kind(), "database"));
        assert(!strcmp(pl_db_query(file, "SELECT _id,name FROM items ORDER BY _id", NULL, ""), before[i]));
        pl_db_query(file, "DROP TRIGGER stopper", NULL, "");
        assert(!pl_db_keep(file, "items", next[i]));
        assert(!strcmp(pl_db_query(file, "SELECT _id,name FROM items ORDER BY _id", NULL, ""), expected[i]));
    }
    pl_db_query(file, "CREATE TABLE journal (_id INTEGER PRIMARY KEY, _order REAL, name TEXT)", NULL, "");
    pl_db_query(file, "INSERT INTO journal VALUES (71, 1, 'old')", NULL, "");
    assert(!pl_db_keep(file, "journal", pl_db_rows(file, "journal")));
    pl_db_query(file, "CREATE TRIGGER stopper BEFORE UPDATE ON journal BEGIN SELECT RAISE(IGNORE); END", NULL, "");
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_db_keep_all(pl_db_keep_add(pl_db_keep_add(NULL, file, "items", "[{\"name\": \"paired\"}]"), file, "journal", "[{\"name\": \"paired\"}]"));
        fprintf(stderr, "ignored paired write reported as success\n");
        return 1;
    }
    assert(!strcmp(pl_error_kind(), "database"));
    assert(!strcmp(pl_db_query(file, "SELECT name FROM items", NULL, ""), "[{\"name\": \"new\"}]"));
    assert(!strcmp(pl_db_query(file, "SELECT name FROM journal", NULL, ""), "[{\"name\": \"old\"}]"));
    pl_db_query(file, "DROP TRIGGER stopper", NULL, "");
    pl_db_keep_all(pl_db_keep_add(pl_db_keep_add(NULL, file, "items", "[{\"name\": \"paired\"}]"), file, "journal", "[{\"name\": \"paired\"}]"));
    assert(!strcmp(pl_db_query(file, "SELECT _id,name FROM items", NULL, ""), "[{\"_id\": 41, \"name\": \"paired\"}]"));
    assert(!strcmp(pl_db_query(file, "SELECT _id,name FROM journal", NULL, ""), "[{\"_id\": 71, \"name\": \"paired\"}]"));
    puts("ignored writes roll back and retry preserves identity");
}
