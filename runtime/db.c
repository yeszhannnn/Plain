#define _GNU_SOURCE
/* SQLite: "run the query "..." on "app.db" with a and b and remember the rows as rows". */
#define PL_WITH_SQLITE
#include "libs.h"
#include <pthread.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <errno.h>
#include <ctype.h>
#include <poll.h>
#include <strings.h>

#include "json.h"
/* Independent diagnostics only. The event writer never sees SQL, values,
 * connection information or exception text. */
typedef struct { const char *file; int line; int64_t start; } QueryTrace;
static pthread_once_t query_trace_once = PTHREAD_ONCE_INIT;
static int64_t query_limit_ns = -1;

static void query_trace_config(void) {
    const char *s = getenv("PLAIN_SLOW_QUERY_MS");
    if (!s || !*s || strlen(s) > 10) return;
    int64_t value = 0;
    for (; *s; s++) {
        if (*s < '0' || *s > '9') return;
        value = value * 10 + (*s - '0');
    }
    if (value <= INT32_MAX) query_limit_ns = value * INT64_C(1000000);
}

static int64_t query_clock(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t) != 0 || t.tv_sec < 0 ||
        (uint64_t)t.tv_sec > (uint64_t)(INT64_MAX - t.tv_nsec) / INT64_C(1000000000)) return -1;
    return (int64_t)t.tv_sec * INT64_C(1000000000) + t.tv_nsec;
}

static QueryTrace query_trace_start(const char *file, int line) {
    int prior = errno;
    QueryTrace trace = {file, line, -1};
    pthread_once(&query_trace_once, query_trace_config);
    if (query_limit_ns >= 0 && line > 0) trace.start = query_clock();
    errno = prior;
    return trace;
}

static void query_trace_end(const QueryTrace *trace, int failed) {
    if (!trace || trace->start < 0) return;
    int prior = errno;
    int64_t end = query_clock();
    if (end >= trace->start && end - trace->start >= query_limit_ns) {
        char label[257];
        size_t n = 0;
        const unsigned char *p = (const unsigned char *)nz(trace->file);
        for (; *p && n < sizeof label - 1; p++) {
            unsigned c = *p;
            label[n++] = ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
                         (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.') ? (char)c : '_';
        }
        label[n] = 0;
        fprintf(stderr, "plain_slow_query elapsed_ns=%lld file=%s line=%d outcome=%s\n",
                (long long)(end - trace->start), n ? label : "-", trace->line, failed ? "error" : "ok");
    }
    errno = prior;
}

#include "pool.h"
#include "postgres.h"
#include "mysql.h"

/* values: one slot per "?" in the query; descs: their type codes, separated by commas */
static int have_sqlite;
static pthread_once_t db_once = PTHREAD_ONCE_INIT;
static void db_start(void) { have_sqlite = pl_load_sqlite(); }

static pthread_mutex_t database_lock = PTHREAD_MUTEX_INITIALIZER;
static char *database_paths[64];
static int database_count;

static void track_database(const char *file) {
    if (!*file || !strcmp(file, ":memory:")) return;
    pthread_mutex_lock(&database_lock);
    int i = 0;
    while (i < database_count && strcmp(database_paths[i], file)) i++;
    if (i == database_count && database_count < 64) database_paths[database_count++] = pl_strdup(file);
    pthread_mutex_unlock(&database_lock);
}

#include "postgres_shared.h"

int pl_databases_healthy(void) {
    char *paths[64];
    pthread_mutex_lock(&database_lock);
    int n = database_count;
    memcpy(paths, database_paths, (size_t)n * sizeof *paths);
    pthread_mutex_unlock(&database_lock);
    for (int i = 0; i < n; i++) {
        if (pg_selected(paths[i])) { if (!pg_healthy(paths[i])) return 0; continue; }
        if (my_selected(paths[i])) { if (!my_healthy(paths[i])) return 0; continue; }
        sqlite3 *db = NULL;
        sqlite3_stmt *st = NULL;
        int ok = sqlite3_open_v2(paths[i], &db, 1, NULL) == SQLITE_OK;  /* SQLITE_OPEN_READONLY */
        if (ok) {
            sqlite3_busy_timeout(db, 100);
            ok = sqlite3_prepare_v2(db, "PRAGMA schema_version", -1, &st, NULL) == SQLITE_OK &&
                 sqlite3_step(st) == SQLITE_ROW;
        }
        if (st) sqlite3_finalize(st);
        if (db) sqlite3_close(db);
        if (!ok) return 0;
    }
    return 1;
}

static void append_query_row(Buf *b, sqlite3_stmt *st, int row) {
    buf_puts(b, row ? ", {" : "{");
    int n = sqlite3_column_count(st);
    for (int c = 0; c < n; c++) {
        if (c) buf_puts(b, ", ");
        json_text(b, sqlite3_column_name(st, c));
        buf_puts(b, ": ");
        switch (sqlite3_column_type(st, c)) {
        case SQLITE_INTEGER: {
            char tmp[32];
            snprintf(tmp, sizeof tmp, "%lld", (long long)sqlite3_column_int64(st, c));
            buf_puts(b, tmp);
            break;
        }
        case SQLITE_FLOAT: json_float(b, sqlite3_column_double(st, c)); break;
        case SQLITE_TEXT: json_text(b, (const char *)sqlite3_column_text(st, c)); break;
        default: buf_puts(b, "null");
        }
    }
    buf_putc(b, '}');
}

/* Match the reference's single-statement boundary. Do not prepare the
 * suffix: some SQLite PRAGMAs have effects during preparation itself. */
static int query_has_suffix(const char *tail) {
    while (tail && *tail) {
        if (strchr(" \t\r\n\f", *tail)) { tail++; continue; }
        if (tail[0] == '-' && tail[1] == '-') {
            while (*tail && *tail != '\n') tail++;
            continue;
        }
        if (tail[0] == '/' && tail[1] == '*') {
            const char *end = strstr(tail + 2, "*/");
            if (!end) return 0;
            tail = end + 2;
            continue;
        }
        return 1;
    }
    return 0;
}

static char *db_query_at(const char *db, const char *sql, List *values, const char *descs,
                     const char *source, int32_t line) {
    QueryTrace trace = query_trace_start(source, line);
    if (pg_app_target && !pg_selected(nz(db))) {
        query_trace_end(&trace, 1);
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    }
    if (pg_selected(nz(db))) {
        char *rows = pg_query(db, nz(sql), values, descs, &trace);
        track_database(db);
        query_trace_end(&trace, 0);
        return rows;
    }
    if (my_selected(nz(db))) {
        char *rows = my_query(db, nz(sql), values, descs, &trace);
        track_database(db);
        query_trace_end(&trace, 0);
        return rows;
    }
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        query_trace_end(&trace, 1);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    sqlite3 *h;
    sqlite3_stmt *st = NULL;
    char err[1024] = {0};
    if (sqlite3_open(nz(db), &h) != SQLITE_OK) {
        snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
        sqlite3_close(h);
        query_trace_end(&trace, 1);
        pl_fail_kind("database", "The database said: %s.", err);
    }
    track_database(nz(db));
    sqlite3_busy_timeout(h, 10000); /* rules run at the same time: wait for another's write, up to 10 seconds */
    const char *tail = NULL;
    if (sqlite3_prepare_v2(h, nz(sql), -1, &st, &tail) != SQLITE_OK) goto failed;
    if (query_has_suffix(tail)) {
        snprintf(err, sizeof err, "You can only execute one statement at a time");
        goto failed;
    }
    int64_t supplied = pl_list_len(values);
    int expected = st ? sqlite3_bind_parameter_count(st) : 0;
    if (supplied != expected) {
        snprintf(err, sizeof err, "Incorrect number of bindings supplied. The current statement uses %d, and there are %lld supplied",
                 expected, (long long)supplied);
        goto failed;
    }
    const char *d = descs;
    for (int64_t i = 0; i < supplied; i++) {
        int64_t v = values->items[i];
        int k = (int)i + 1;
        int bind_rc;
        if (*d == 's') bind_rc = sqlite3_bind_text(st, k, nz((const char *)(intptr_t)v), -1, SQLITE_TRANSIENT);
        else if (*d == 'f') {
            double x;
            memcpy(&x, &v, sizeof x);
            bind_rc = sqlite3_bind_double(st, k, x);
        } else if (*d == 'C') bind_rc = sqlite3_bind_double(st, k, (double)v / pl_money_scale(d));
        else bind_rc = sqlite3_bind_int64(st, k, *d == 'b' ? (v != 0) : v);
        if (bind_rc != SQLITE_OK) goto failed;
        d = pl_skip_desc(d);
        if (*d == ',') d++;
    }
    Buf b = {0};
    buf_putc(&b, '[');
    int rows = 0, rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) append_query_row(&b, st, rows++);
    if (rc != SQLITE_DONE) goto failed;
    buf_putc(&b, ']');
    sqlite3_finalize(st);
    sqlite3_close(h);
    char *result = buf_take(&b);
    query_trace_end(&trace, 0);
    return result;
failed:
    if (!err[0]) snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
    sqlite3_finalize(st);
    sqlite3_close(h);
    query_trace_end(&trace, 1);
    pl_fail_kind("database", "The database said: %s.", err);
}

/* ── Kinds kept in a database by themselves: "the app keeps shards in the database "ops.db"." ──
   The list is a table with a row for each thing and a column for each field, and two columns of its own: _id and
   "_order" (where the thing is in the list). At the start the rows are read back (pl_db_rows); when a rule ends,
   pl_db_keep compares the list with what was written last time and writes only the rows that changed, in one
   transaction: things added at the end are inserted, a thing taken out is deleted, a changed thing is updated in
   place (its _id stays). A field the kind gained becomes a new column (old rows read it as empty); a field the kind
   lost keeps its column and values, which are read again if the field comes back. Texts and numbers are kept as
   SQLite values; yes/no, lists and things inside things as JSON (a BLOB), so nothing is read back as the wrong type. */

typedef struct {
    int64_t id;
    double order;
    char *json; /* the thing as JSON when it was last written; NULL right after reading (not compared yet) */
} Row;

typedef struct {
    char *file, *table;
    Row *rows;
    int n, cap;
    char **unique;          /* the columns of its declared indexes, when one of them is unique */
    int nunique;
    long long checked;      /* pl_shared_changes when the rows were last compared with the list, or -1 */
} Kept;

static Kept *kept;
static int nkept;
static pthread_mutex_t kept_lock = PTHREAD_MUTEX_INITIALIZER;

static Kept *kept_of(const char *file, const char *table) {
    for (int i = 0; i < nkept; i++)
        if (!strcmp(kept[i].file, file) && !strcmp(kept[i].table, table)) return &kept[i];
    kept = realloc(kept, (size_t)(nkept + 1) * sizeof *kept);
    Kept *k = &kept[nkept++];
    memset(k, 0, sizeof *k);
    k->file = strdup(file);
    k->table = strdup(table);
    k->checked = -1;
    return k;
}

static void kept_row(Kept *k, int64_t id, double order, char *json) {
    if (k->n == k->cap) {
        k->cap = k->cap ? k->cap * 2 : 16;
        k->rows = realloc(k->rows, (size_t)k->cap * sizeof *k->rows);
    }
    k->rows[k->n++] = (Row){id, order, json};
}

static void quoted(Buf *b, const char *name) {
    buf_putc(b, '"');
    for (const char *p = name; *p; p++) {
        if (*p == '"') buf_putc(b, '"');
        buf_putc(b, *p);
    }
    buf_putc(b, '"');
}


#ifdef PL_INTERNAL_MIXED_FIXTURES
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <errno.h>
extern int sqlite3_deserialize(sqlite3 *, const char *, unsigned char *,
                               long long, long long, unsigned);
extern int sqlite3_exec(sqlite3 *, const char *, void *, void *, char **);
static _Thread_local sqlite3 *active_cap;
static sqlite3 *notes_cap;
static unsigned char *notes_image;
static pthread_once_t cap_once = PTHREAD_ONCE_INIT;
static void cap_close(sqlite3 *db) {
    if (!active_cap || db != active_cap) sqlite3_close(db);
}
static void cap_rollback(sqlite3 *db) {
    if (active_cap && db == active_cap) {
        sqlite3_exec(db,"ROLLBACK",NULL,NULL,NULL);
    }
    else sqlite3_close(db);
}
static void notes_shutdown(void) {
    if (notes_cap && sqlite3_close(notes_cap) == SQLITE_OK) free(notes_image);
}
static void notes_init(void) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) return;
    const char *text=getenv("PLAIN_PRIVATE_NOTES_FD");
    char *end=NULL;
    if (!text) return;
    long fd=strtol(text,&end,10);
    if (*end || fd<3 || fd>1000000) return;
    struct stat st;
    int flags=fcntl(fd,F_GETFL), seals=fcntl(fd,F_GET_SEALS);
    size_t cap=1024*1024;
    if (flags<0 || (flags&O_ACCMODE)!=O_RDONLY || seals<0 || (seals&15)!=15 ||
        fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_size<=0 || st.st_size>(off_t)cap) return;
    unsigned char *image=calloc(1,cap);
    if (!image) return;
    off_t pos=0;
    while(pos<st.st_size) {
        ssize_t n=pread(fd,image+pos,st.st_size-pos,pos);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) { free(image); return; }
        pos+=n;
    }
    close(fd);
    sqlite3 *db=NULL;
    if (sqlite3_open(":memory:",&db)!=SQLITE_OK ||
        sqlite3_deserialize(db,"main",image,st.st_size,cap,0)!=SQLITE_OK ||
        sqlite3_exec(db,"PRAGMA temp_store=MEMORY; PRAGMA trusted_schema=OFF",NULL,NULL,NULL)!=SQLITE_OK) {
        if (db) sqlite3_close(db);
        free(image);
        return;
    }
    notes_image=image;
    notes_cap=db;
    atexit(notes_shutdown);
}
static void notes_select(void) {
    pthread_once(&cap_once,notes_init);
    if (!notes_cap) pl_fail_kind("database","Missing owned notes fixture capability.");
    active_cap=notes_cap;
}

#else
#define active_cap ((sqlite3 *)0)
#define cap_close(h) sqlite3_close(h)
#define cap_rollback(h) sqlite3_close(h)
#endif

static _Noreturn void kept_fail(sqlite3 *h, sqlite3_stmt *st) {
    char err[1024];
    snprintf(err, sizeof err, "%s", sqlite3_errmsg(h));
    if (st) sqlite3_finalize(st);
    cap_rollback(h);
    #ifdef PL_INTERNAL_MIXED_FIXTURES
    active_cap=NULL;
    #endif
    pthread_mutex_unlock(&kept_lock);
    pl_fail_kind("database", "The database said: %s.", err);
}

static sqlite3 *kept_open(const char *file) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    if (active_cap) return active_cap;
    sqlite3 *h;
    if (sqlite3_open(file, &h) != SQLITE_OK) kept_fail(h, NULL);
    track_database(file);
    sqlite3_busy_timeout(h, 10000);
    return h;
}

static void kept_run(sqlite3 *h, const char *sql) {
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(h, sql, -1, &st, NULL) != SQLITE_OK) kept_fail(h, st);
    int rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
    }
    if (rc != SQLITE_DONE) kept_fail(h, st);
    sqlite3_finalize(st);
}

static const char *skip_ws(const char *p) {
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    return p;
}

/* The members of a JSON object: calls back with each key, its value and the value as written. */
typedef void (*Member)(void *ctx, const char *key, J *v, const char *raw, size_t n);
static void members(const char *text, Member f, void *ctx) {
    const char *p = skip_ws(text);
    if (*p != '{') return;
    p = skip_ws(p + 1);
    while (*p && *p != '}') {
        J *key = jparse(p);
        p = skip_ws(jparse_end());
        if (!key || key->type != J_STR || *p != ':') {
            jfree(key);
            return;
        }
        const char *start = skip_ws(p + 1);
        J *v = jparse(start);
        const char *end = jparse_end();
        if (!v) {
            jfree(key);
            return;
        }
        f(ctx, key->s, v, start, (size_t)(end - start));
        jfree(key);
        jfree(v);
        p = skip_ws(end);
        if (*p == ',') p = skip_ws(p + 1);
    }
}

typedef struct WriteGroup WriteGroup;

typedef struct {
    Kept *k;
    sqlite3 *h;
    sqlite3_stmt *st;
    Buf *sql;
    int count, slot, bind_status;
    /* Candidate column names and rows stay private until SQLite commits.
     * Unchanged row JSON is borrowed. */
    char **items, **cols;
    Row *rows;
    J *index_plan;
    int nitems, ncols, colcap;
    int pre, post, old_middle, new_middle, fresh;
    WriteGroup *group;
} Writing;

struct WriteGroup { Writing *writes; int n; };

/* Closing a connection rolls back what was not committed on it. */
static void group_close(WriteGroup *g) {
    for (int i = 0; i < g->n; i++) {
        sqlite3 *h = g->writes[i].h;
        if (!h) continue;
        for (int j = i; j < g->n; j++) if (g->writes[j].h == h) g->writes[j].h = NULL;
        sqlite3_close(h);
    }
}

static void writing_discard(Writing *w) {
    if (w->index_plan) jfree(w->index_plan);
    for (int i = 0; i < w->nitems; i++) free(w->items[i]);
    free(w->items);
    free(w->rows);
    if (w->cols) {
        for (int i = 0; i < w->ncols; i++) free(w->cols[i]);
        free(w->cols);
    }
}

/* A row that repeats a value of a unique index is a visitor's mistake, not the database's: say which fields.
 * "UNIQUE constraint failed: parcels.code" becomes "This code is already in use." */
static int refused_unique(const char *message, char *text, size_t size) {
    static const char start[] = "UNIQUE constraint failed: ";
    if (strncmp(message, start, sizeof start - 1)) return 0;
    const char *p = message + sizeof start - 1;
    if (!strncmp(p, "index ", 6)) return 0;
    Buf b = {0};
    buf_puts(&b, "This ");
    int n = 0;
    while (*p) {
        const char *stop = strstr(p, ", "), *end = stop ? stop : p + strlen(p), *dot = strchr(p, '.');
        if (n++) buf_puts(&b, stop ? ", " : " and ");
        for (p = dot && dot < end ? dot + 1 : p; p < end; p++) buf_putc(&b, *p == '_' ? ' ' : *p);
        if (stop) p += 2;
    }
    buf_puts(&b, n > 1 ? " are already in use together." : " is already in use.");
    snprintf(text, size, "%s", buf_take(&b));
    return 1;
}

static _Noreturn void writing_error(Writing *w, const char *message) {
    char err[1024], refusal[1100];
    snprintf(err, sizeof err, "%s", message ? message : "");
    int refused = w->rows && refused_unique(err, refusal, sizeof refusal);
    if (w->st) sqlite3_finalize(w->st);
    if (w->group) {
        WriteGroup *g = w->group;
        group_close(g);
        for (int i = 0; i < g->n; i++) writing_discard(&g->writes[i]);
        free(g->writes);
        pthread_mutex_unlock(&kept_lock);
        if (!message) pl_fail_kind("database", PL_NO_SQLITE);
        if (refused) pl_fail_kind("unique", "%s", refusal);
        pl_fail_kind("database", "The database said: %s.", err);
    }
    cap_rollback(w->h); /* rolls back an uncommitted kept-table write */
#ifdef PL_INTERNAL_MIXED_FIXTURES
    active_cap = NULL;
#endif
    writing_discard(w);
    pthread_mutex_unlock(&kept_lock);
    if (refused) pl_fail_kind("unique", "%s", refusal);
    pl_fail_kind("database", "The database said: %s.", err);
}

static _Noreturn void writing_fail(Writing *w) { writing_error(w, sqlite3_errmsg(w->h)); }

static void writing_open(Writing *w) {
    pthread_once(&db_once, db_start);
    if (!have_sqlite) {
        writing_discard(w);
        pthread_mutex_unlock(&kept_lock);
        pl_fail_kind("database", PL_NO_SQLITE);
    }
    if (active_cap) { w->h = active_cap; return; }
    if (sqlite3_open(w->k->file, &w->h) != SQLITE_OK) writing_fail(w);
    track_database(w->k->file);
    sqlite3_busy_timeout(w->h, 10000);
}

static void writing_run(Writing *w, const char *sql) {
    if (sqlite3_prepare_v2(w->h, sql, -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    int rc;
    while ((rc = sqlite3_step(w->st)) == SQLITE_ROW) {
    }
    if (rc != SQLITE_DONE) writing_fail(w);
    sqlite3_finalize(w->st);
    w->st = NULL;
}

/* SQLite folds ASCII letters (not Unicode) in identifier comparisons. */
static int same_column(const char *a, const char *b) {
    while (*a && *b) {
        unsigned char x = *a++, y = *b++;
        if (x >= 'A' && x <= 'Z') x += 'a' - 'A';
        if (y >= 'A' && y <= 'Z') y += 'a' - 'A';
        if (x != y) return 0;
    }
    return *a == *b;
}

static void plan_column(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    (void)v, (void)raw, (void)n;
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    for (int i = 0; i < sqlite3_column_count(w->st); i++)
        if (same_column(sqlite3_column_name(w->st, i), key)) return;
    for (int i = 0; i < w->ncols; i++)
        if (same_column(w->cols[i], key)) return;
    if (w->ncols == w->colcap) {
        w->colcap = w->colcap ? w->colcap * 2 : 8;
        w->cols = realloc(w->cols, (size_t)w->colcap * sizeof *w->cols);
    }
    w->cols[w->ncols++] = strdup(key);
}

#include "db_migrations.h"
#include "db_renames.h"

/* Run fallible SQLite operations after releasing JSON iterator temporaries. */
static void add_columns(Writing *w) {
    if (w->ncols && !active_cap) {
        migration_ready(w);
        migration_check_retired(w);
    }
    for (int i = 0; i < w->ncols; i++) {
        Buf b = {0};
        buf_puts(&b, "ALTER TABLE ");
        quoted(&b, w->k->table);
        buf_puts(&b, " ADD COLUMN ");
        quoted(&b, w->cols[i]);
        writing_run(w, buf_take(&b));
        if (!active_cap) migration_append(w, w->cols[i]);
    }
}

/* The compiler passes quoted SQL and the columns of one checked kept model. No user data enters this plan. */
int64_t pl_db_indexes(const char *file, const char *table, const char *plan) {
#ifdef PL_INTERNAL_MIXED_FIXTURES
    (void)file; (void)table; (void)plan;
    pl_fail_kind("database", "Declared indexes are not available in sealed fixtures.");
#else
    if (pg_app_target || pg_selected(nz(file)) || my_selected(nz(file)))
        pl_fail_kind("database", "Declared indexes require an ordinary kept SQLite database.");
    pthread_mutex_lock(&kept_lock);
    Writing w = {.k = kept_of(nz(file), nz(table))};
    writing_open(&w);
    w.index_plan = jparse(plan);
    if (!w.index_plan || w.index_plan->type != J_ARR || w.index_plan->len != 2 ||
        w.index_plan->items[0]->type != J_ARR || w.index_plan->items[1]->type != J_ARR)
        writing_error(&w, "Invalid declared index plan");
    writing_run(&w, "BEGIN IMMEDIATE");
    Buf sql = {0};
    buf_puts(&sql, "SELECT * FROM ");
    quoted(&sql, table);
    buf_puts(&sql, " LIMIT 0");
    if (sqlite3_prepare_v2(w.h, buf_take(&sql), -1, &w.st, NULL) != SQLITE_OK) writing_fail(&w);
    J *columns = w.index_plan->items[0];
    for (int i = 0; i < columns->len; i++) {
        J *col = columns->items[i];
        if (col->type != J_STR) writing_error(&w, "Invalid declared index plan");
        plan_column(&w, col->s, NULL, NULL, 0);
    }
    sqlite3_finalize(w.st);
    w.st = NULL;
    add_columns(&w);
    J *entries = w.index_plan->items[1];
    int unique = 0;
    for (int i = 0; i < entries->len; i++) {
        J *entry = entries->items[i];
        if (entry->type != J_ARR || entry->len != 2 ||
            entry->items[0]->type != J_STR || entry->items[1]->type != J_STR)
            writing_error(&w, "Invalid declared index plan");
        const char *name = entry->items[0]->s, *ddl = entry->items[1]->s;
        unique |= !strncmp(name, "plain_u_", 8);
        if (sqlite3_prepare_v2(w.h, "SELECT sql FROM sqlite_master WHERE name = ? COLLATE NOCASE",
                               -1, &w.st, NULL) != SQLITE_OK ||
            sqlite3_bind_text(w.st, 1, name, -1, SQLITE_TRANSIENT) != SQLITE_OK) writing_fail(&w);
        int rc = sqlite3_step(w.st);
        if (rc == SQLITE_ROW) {
            const unsigned char *defined = sqlite3_column_text(w.st, 0);
            if (!defined || strcmp((const char *)defined, ddl) != 0)
                writing_error(&w, "A declared index name is already used by a different schema");
        } else if (rc != SQLITE_DONE) writing_fail(&w);
        sqlite3_finalize(w.st);
        w.st = NULL;
        if (rc == SQLITE_DONE) writing_run(&w, ddl);
    }
    writing_run(&w, "COMMIT");
    cap_close(w.h);
    if (unique && !w.k->unique) {
        w.k->unique = malloc((size_t)columns->len * sizeof *w.k->unique);
        for (int i = 0; i < columns->len; i++) w.k->unique[w.k->nunique++] = strdup(columns->items[i]->s);
    }
    writing_discard(&w);
    pthread_mutex_unlock(&kept_lock);
    return 0;
#endif
}

static void name_column(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    (void)v, (void)raw, (void)n;
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    if (w->count++) buf_puts(w->sql, ", ");
    quoted(w->sql, key);
    if (w->slot) buf_puts(w->sql, " = ?"); /* an update: "name" = ? */
}

static void bind_value(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    Writing *w = ctx;
    if (same_column(key, "_id") || same_column(key, "_order")) return;
    if (w->bind_status != SQLITE_OK) return;
    int at = ++w->slot;
    if (v->type == J_STR) w->bind_status = sqlite3_bind_text(w->st, at, v->s, -1, SQLITE_TRANSIENT);
    else if (v->type == J_NUM && v->is_float) w->bind_status = sqlite3_bind_double(w->st, at, v->d);
    else if (v->type == J_NUM) w->bind_status = sqlite3_bind_int64(w->st, at, v->i);
    else if (v->type == J_NULL) w->bind_status = sqlite3_bind_null(w->st, at);
    else w->bind_status = sqlite3_bind_blob(w->st, at, raw, (int)n, SQLITE_TRANSIENT); /* JSON */
}

static void kept_step(Writing *w) {
    if (sqlite3_step(w->st) != SQLITE_DONE) writing_fail(w);
    /* An ignored trigger or stale row identity can return SQLITE_DONE
       without writing anything. Do not publish a false cache update. */
    if (sqlite3_changes(w->h) != 1)
        writing_error(w, "A kept row write did not affect exactly one row");
    sqlite3_finalize(w->st);
    w->st = NULL;
}

static void update_row(Writing *w, int64_t id, const char *json) {
    Buf sql = {0};
    buf_puts(&sql, "UPDATE ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " SET ");
    w->sql = &sql, w->count = 0, w->slot = 1;
    members(json, name_column, w);
    if (!w->count) return;
    buf_puts(&sql, " WHERE _id = ?");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    w->slot = 0;
    members(json, bind_value, w);
    /* Let members release its parse temporaries before rolling back. */
    if (w->bind_status != SQLITE_OK || sqlite3_bind_int64(w->st, w->slot + 1, id) != SQLITE_OK) writing_fail(w);
    kept_step(w);
}

static int64_t insert_row(Writing *w, double order, const char *json) {
    Buf sql = {0};
    buf_puts(&sql, "INSERT INTO ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " (\"_order\"");
    w->sql = &sql, w->count = 1, w->slot = 0;
    members(json, name_column, w);
    buf_puts(&sql, ") VALUES (?");
    for (int i = 1; i < w->count; i++) buf_puts(&sql, ", ?");
    buf_puts(&sql, ")");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    if (sqlite3_bind_double(w->st, 1, order) != SQLITE_OK) writing_fail(w);
    w->slot = 1;
    members(json, bind_value, w);
    if (w->bind_status != SQLITE_OK) writing_fail(w);
    kept_step(w);
    return (int64_t)sqlite3_last_insert_rowid(w->h);
}

static void delete_row(Writing *w, int64_t id) {
    Buf sql = {0};
    buf_puts(&sql, "DELETE FROM ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " WHERE _id = ?");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
    if (sqlite3_bind_int64(w->st, 1, id) != SQLITE_OK) writing_fail(w);
    kept_step(w);
}

/* A failed reload must not discard identities from the last successful load.
   Publish only after the whole new row set has been read. */
static void publish_loaded_rows(const char *file, const char *table, Kept *incoming) {
    Kept *k = kept_of(file, table);
    for (int i = 0; i < k->n; i++) free(k->rows[i].json);
    free(k->rows);
    k->rows = incoming->rows;
    k->n = incoming->n;
    k->cap = incoming->cap;
}

/* The rows of the table, as a JSON list of things in their order; "" when the table is new (the program's own
   first things are kept then). */
static char *db_rows(const char *file, const char *table) {
    if (pg_app_target && !pg_selected(nz(file)))
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    if (pg_selected(nz(file)) || my_selected(nz(file))) {
        char *rows = pg_selected(file) ? pg_rows(file, nz(table)) : my_rows(file, nz(table));
        track_database(file);
        return rows;
    }
    file = nz(file), table = nz(table);
    pthread_mutex_lock(&kept_lock);
    Kept incoming = {0};
    sqlite3 *h = kept_open(file);
    sqlite3_stmt *st = NULL;
    if (sqlite3_prepare_v2(h, "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? COLLATE NOCASE", -1, &st, NULL) !=
        SQLITE_OK)
        kept_fail(h, st);
    if (sqlite3_bind_text(st, 1, table, -1, SQLITE_TRANSIENT) != SQLITE_OK)
        kept_fail(h, st);
    int existence = sqlite3_step(st);
    if (existence != SQLITE_ROW && existence != SQLITE_DONE) kept_fail(h, st);
    int found = existence == SQLITE_ROW;
    sqlite3_finalize(st);
    Buf sql = {0};
    if (!found) {
        buf_puts(&sql, "CREATE TABLE ");
        quoted(&sql, table);
        buf_puts(&sql, " (_id INTEGER PRIMARY KEY, \"_order\" REAL NOT NULL)");
        kept_run(h, buf_take(&sql));
        cap_close(h);
        publish_loaded_rows(file, table, &incoming);
        pthread_mutex_unlock(&kept_lock);
        return pl_strdup("");
    }
    buf_puts(&sql, "SELECT * FROM ");
    quoted(&sql, table);
    buf_puts(&sql, " ORDER BY \"_order\", _id");
    if (sqlite3_prepare_v2(h, buf_take(&sql), -1, &st, NULL) != SQLITE_OK) kept_fail(h, st);
    int n = sqlite3_column_count(st), idc = -1, orderc = -1;
    for (int c = 0; c < n; c++) {
        const char *name = sqlite3_column_name(st, c);
        if (same_column(name, "_id")) idc = c;
        else if (same_column(name, "_order")) orderc = c;
    }
    Buf b = {0};
    buf_putc(&b, '[');
    int rows = 0, rc;
    while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
        buf_puts(&b, rows++ ? ", {" : "{");
        int fields = 0;
        for (int c = 0; c < n; c++) {
            int type = sqlite3_column_type(st, c);
            if (c == idc || c == orderc || type == SQLITE_NULL) continue;
            if (fields++) buf_puts(&b, ", ");
            json_text(&b, sqlite3_column_name(st, c));
            buf_puts(&b, ": ");
            if (type == SQLITE_INTEGER) {
                char tmp[32];
                snprintf(tmp, sizeof tmp, "%lld", (long long)sqlite3_column_int64(st, c));
                buf_puts(&b, tmp);
            } else if (type == SQLITE_FLOAT) json_float(&b, sqlite3_column_double(st, c));
            else if (type == SQLITE_TEXT) json_text(&b, (const char *)sqlite3_column_text(st, c));
            else buf_put(&b, sqlite3_column_blob(st, c), (size_t)sqlite3_column_bytes(st, c));
        }
        buf_putc(&b, '}');
        kept_row(&incoming, idc >= 0 ? (int64_t)sqlite3_column_int64(st, idc) : rows,
                 orderc >= 0 ? sqlite3_column_double(st, orderc) : rows, NULL);
    }
    if (rc != SQLITE_DONE) {
        free(incoming.rows);
        kept_fail(h, st);
    }
    buf_putc(&b, ']');
    sqlite3_finalize(st);
    cap_close(h);
    publish_loaded_rows(file, table, &incoming);
    pthread_mutex_unlock(&kept_lock);
    return buf_take(&b);
}

/* The things of a JSON list, each as written. */
static char **split_items(const char *json, int *count) {
    char **out = NULL;
    int n = 0, cap = 0;
    const char *p = skip_ws(nz(json));
    if (*p == '[') {
        p = skip_ws(p + 1);
        while (*p && *p != ']') {
            J *v = jparse(p);
            const char *end = jparse_end();
            if (!v) break;
            jfree(v);
            if (n == cap) {
                cap = cap ? cap * 2 : 16;
                out = realloc(out, (size_t)cap * sizeof *out);
            }
            out[n++] = strndup(p, (size_t)(end - p));
            p = skip_ws(end);
            if (*p == ',') p = skip_ws(p + 1);
        }
    }
    *count = n;
    return out;
}

static int same(const char *a, const char *b) { return a && b && !strcmp(a, b); }

static void writing_plan(Writing *w) {
    int n=w->k->n, m=w->nitems;
    w->fresh = n > 0 && !w->k->rows[0].json && n == m;
    if (!w->fresh) {
        while (w->pre < n && w->pre < m && same(w->k->rows[w->pre].json,w->items[w->pre])) w->pre++;
        while (w->post < n-w->pre && w->post < m-w->pre &&
              same(w->k->rows[n-1-w->post].json,w->items[m-1-w->post])) w->post++;
    }
    w->old_middle = n-w->pre-w->post;
    w->new_middle = m-w->pre-w->post;
}

static void unique_value(void *ctx, const char *key, J *v, const char *raw, size_t n) {
    (void)v;
    Writing *w = ctx;
    for (int i = 0; i < w->k->nunique; i++)
        if (same_column(w->k->unique[i], key)) {
            buf_puts(w->sql, key);
            buf_putc(w->sql, '=');
            buf_put(w->sql, raw, n);
            buf_putc(w->sql, ';');
        }
}

/* Rows change one after another, but the list changed at once: two things may have exchanged their codes. Values of
 * a unique index that change are taken away first, so only the final rows are compared. */
static void free_unique_values(Writing *w, const Row *row, const char *json) {
    Buf old = {0}, new = {0}, sql = {0};
    w->sql = &old;
    members(row->json, unique_value, w);
    w->sql = &new;
    members(json, unique_value, w);
    if (!strcmp(old.p ? old.p : "", new.p ? new.p : "")) return;
    buf_puts(&sql, "UPDATE ");
    quoted(&sql, w->k->table);
    buf_puts(&sql, " SET ");
    for (int i = 0; i < w->k->nunique; i++) {
        if (i) buf_puts(&sql, ", ");
        quoted(&sql, w->k->unique[i]);
        buf_puts(&sql, " = NULL");
    }
    buf_puts(&sql, " WHERE _id = ?");
    if (sqlite3_prepare_v2(w->h, buf_take(&sql), -1, &w->st, NULL) != SQLITE_OK ||
        sqlite3_bind_int64(w->st, 1, row->id) != SQLITE_OK) writing_fail(w);
    kept_step(w);
}

static void writing_stage(Writing *w) {
    Kept *k=w->k;
    int n=k->n, m=w->nitems, pre=w->pre, post=w->post;
    int olds=w->old_middle, news=w->new_middle, both=olds<news?olds:news;
    const char *table=k->table;
    char **items=w->items;
    if (w->fresh) {
        w->rows=malloc((size_t)m*sizeof *w->rows);
        for (int i=0;i<m;i++) w->rows[i]=(Row){k->rows[i].id,k->rows[i].order,items[i]};
        return;
    }
    if (!olds && !news) return;
    /* Another connection may have changed the table since we read its rows.
     * Plan from SQLite's schema under this transaction's write reservation. */
    if (news) {
        Buf schema = {0};
        buf_puts(&schema, "SELECT * FROM ");
        quoted(&schema, table);
        buf_puts(&schema, " LIMIT 0");
        if (sqlite3_prepare_v2(w->h, buf_take(&schema), -1, &w->st, NULL) != SQLITE_OK) writing_fail(w);
        for (int i = pre; i < pre + news; i++) members(items[i], plan_column, w);
        sqlite3_finalize(w->st);
        w->st = NULL;
    }
    add_columns(w);
    Row *rows = w->rows = malloc((size_t)(m ? m : 1) * sizeof *rows);
    for (int i = 0; i < pre; i++) rows[i] = k->rows[i];
    if (k->nunique) {
        for (int i = both; i < olds; i++) delete_row(w, k->rows[pre + i].id);
        if (olds > 1)
            for (int i = 0; i < both; i++) free_unique_values(w, &k->rows[pre + i], items[pre + i]);
    }
    for (int i = 0; i < both; i++) { /* changed in place */
        Row *r = &k->rows[pre + i];
        update_row(w, r->id, items[pre + i]);
        rows[pre + i] = (Row){r->id, r->order, items[pre + i]};
    }
    if (!k->nunique)
        for (int i = both; i < olds; i++) delete_row(w, k->rows[pre + i].id); /* taken out */
    double before = pre + both > 0 ? rows[pre + both - 1].order : 0;
    int has_after = post > 0;
    double after = has_after ? k->rows[n - post].order : 0;
    for (int i = both; i < news; i++) { /* added */
        double order = has_after ? (before + after) / 2 : before + 1;
        int64_t id = insert_row(w, order, items[pre + i]);
        rows[pre + i] = (Row){id, order, items[pre + i]};
        before = order;
    }
    for (int i = 0; i < post; i++) rows[pre + news + i] = k->rows[n - post + i];
}

static void writing_publish(Writing *w) {
    if (!w->rows) { writing_discard(w); return; }
    Kept *k=w->k;
    for (int i=w->pre;i<w->pre+w->old_middle;i++) free(k->rows[i].json);
    for (int i=w->pre;i<w->pre+w->new_middle;i++) w->items[i]=NULL;
    free(k->rows);
    k->rows=w->rows;
    k->n=w->nitems;
    k->cap=k->n ? k->n : 1;
    w->rows=NULL;
    writing_discard(w);
}

/* Write what changed in the list since it was read or written last. */
static int64_t db_keep(const char *file, const char *table, const char *json) {
    if (pg_app_target && !pg_selected(nz(file)))
        pl_fail_kind("database", "An app with shared memory cannot use SQLite.");
    if (pg_selected(nz(file)) || my_selected(nz(file))) {
        int64_t result = (pg_selected(file) ? pg_keep : my_keep)(file, nz(table), nz(json));
        track_database(file);
        return result;
    }
    file = nz(file), table = nz(table);
    pthread_mutex_lock(&kept_lock);
    Kept *k = kept_of(file, table);
    int m;
    char **items = split_items(json, &m);
    int fresh = k->n > 0 && !k->rows[0].json;
    if (fresh && k->n == m) { /* just read back: these are the same things */
        for (int i = 0; i < m; i++) k->rows[i].json = items[i];
        free(items);
        k->checked = pl_shared_changes;
        pthread_mutex_unlock(&kept_lock);
        return 0;
    }
    int n = k->n, pre = 0, post = 0;
    while (pre < n && pre < m && same(k->rows[pre].json, items[pre])) pre++;
    while (post < n - pre && post < m - pre && same(k->rows[n - 1 - post].json, items[m - 1 - post])) post++;
    if (pre == n && pre == m) {
        for (int i = 0; i < m; i++) free(items[i]);
        free(items);
        k->checked = pl_shared_changes;
        pthread_mutex_unlock(&kept_lock);
        return 0;
    }
    Writing w = {.k = k, .items = items, .nitems = m, .pre = pre, .post = post,
                 .old_middle = n - pre - post, .new_middle = m - pre - post};
    writing_open(&w);
    writing_run(&w, "BEGIN IMMEDIATE");
    writing_stage(&w);
    writing_run(&w, "COMMIT");
    cap_close(w.h);

    writing_publish(&w);
    k->checked = pl_shared_changes;
    pthread_mutex_unlock(&kept_lock);
    return 0;
}

/* Whether the list may differ from its rows: something that may change what visitors share has begun since they were
 * compared. Pages that only show things don't look through every row. A rule that failed halfway leaves the list due. */
int32_t pl_db_due(const char *file, const char *table) {
    if (pg_app_target || pg_selected(nz(file)) || my_selected(nz(file))) return 1;
    pthread_mutex_lock(&kept_lock);
    int due = kept_of(nz(file), nz(table))->checked != pl_shared_changes;
    pthread_mutex_unlock(&kept_lock);
    return due;
}

/* Lists to compare with their rows, all in one change of the database: a rule changes several of them, and either
 * every row is written or none. */
typedef struct Keep {
    const char *file, *table, *json;
    struct Keep *next;
} Keep;

void *pl_db_keep_add(void *rest, const char *file, const char *table, const char *json) {
    Keep *k = pl_alloc(sizeof *k), *last = rest;
    *k = (Keep){nz(file), nz(table), json, NULL};
    if (!last) return k;
    while (last->next) last = last->next;
    last->next = k;
    return rest;
}

static int64_t db_keep_all(Keep *lists) {
    int n = 0;
    for (Keep *k = lists; k; k = k->next)
        if (active_cap || pg_app_target || pg_selected(k->file) || my_selected(k->file)) db_keep(k->file, k->table, k->json);
        else n++;
    if (!n) return 0;
    pthread_mutex_lock(&kept_lock);
    for (Keep *k = lists; k; k = k->next)       /* they are all there before anything points at them */
        if (!pg_selected(k->file) && !my_selected(k->file)) kept_of(k->file, k->table);
    Writing *w = calloc((size_t)n, sizeof *w);
    WriteGroup g = {.writes = w, .n = n};
    int i = 0, changed = 0;
    for (Keep *k = lists; k; k = k->next) {
        if (pg_selected(k->file) || my_selected(k->file)) continue;
        w[i].k = kept_of(k->file, k->table);
        w[i].group = &g;
        w[i].items = split_items(k->json, &w[i].nitems);
        writing_plan(&w[i]);
        changed |= w[i].fresh || w[i].old_middle || w[i].new_middle;
        i++;
    }
    if (changed) {
        pthread_once(&db_once, db_start);
        if (!have_sqlite) writing_error(&w[0], NULL);
        for (i = 0; i < n; i++) {
            if (!w[i].old_middle && !w[i].new_middle) continue;
            for (int j = 0; j < i && !w[i].h; j++)
                if (w[j].h && !strcmp(w[j].k->file, w[i].k->file)) w[i].h = w[j].h;
            if (w[i].h) continue;
            if (sqlite3_open(w[i].k->file, &w[i].h) != SQLITE_OK) writing_fail(&w[i]);
            track_database(w[i].k->file);
            sqlite3_busy_timeout(w[i].h, 10000);
            writing_run(&w[i], "BEGIN IMMEDIATE");
        }
        for (i = 0; i < n; i++) writing_stage(&w[i]);
        for (i = 0; i < n; i++) {               /* a database file each, once */
            int first = w[i].h != NULL;
            for (int j = 0; j < i; j++) first &= w[j].h != w[i].h;
            if (first) writing_run(&w[i], "COMMIT");
        }
    }
    group_close(&g);
    for (i = 0; i < n; i++) {
        writing_publish(&w[i]);
        w[i].k->checked = pl_shared_changes;
    }
    free(w);
    pthread_mutex_unlock(&kept_lock);
    return 0;
}

void *pl_try_push(void);
void pl_try_pop(void);
_Noreturn void pl_fail_again(void);

/* The operation implementation cleans up before raising; this outer trap only finalizes
 * tracing and rethrows the original database error and its authored location. */
#define TRACE_DB(OP, CALL, T) \
    PlTrace trace = {0}; \
    db_trace_begin(&trace, (OP), NULL); \
    if (!trace.op) return CALL; \
    jmp_buf *trap = (jmp_buf *)pl_try_push(); \
    if (setjmp(*trap) != 0) { \
        pl_trace_end(&trace, 1); \
        pl_fail_again(); \
    } \
    T result = CALL; \
    pl_try_pop(); \
    pl_trace_end(&trace, 0); \
    return result

static void db_trace_begin(PlTrace *trace, PlTraceOp op, const char *remote) {
#ifdef PL_INTERNAL_MIXED_FIXTURES
    (void)trace; (void)op; (void)remote;
#else
    pl_trace_begin(trace, op, remote);
#endif
}

char *pl_db_query_at(const char *file, const char *sql, List *values, const char *descs,
                     const char *source, int32_t line) {
    TRACE_DB(PL_TRACE_QUERY, db_query_at(file, sql, values, descs, source, line), char *);
}
/* Keep the existing runtime entry for already-emitted native modules. */
char *pl_db_query(const char *db, const char *sql, List *values, const char *descs) {
    return pl_db_query_at(db, sql, values, descs, NULL, 0);
}

char *pl_db_rows(const char *file, const char *table) {
    TRACE_DB(PL_TRACE_LOAD, db_rows(file, table), char *);
}
int64_t pl_db_keep(const char *file, const char *table, const char *json) {
    TRACE_DB(PL_TRACE_KEEP, db_keep(file, table, json), int64_t);
}
int64_t pl_db_keep_all(void *lists) {
    TRACE_DB(PL_TRACE_KEEP, db_keep_all(lists), int64_t);
}
#undef TRACE_DB

#ifdef PL_INTERNAL_MIXED_FIXTURES
char *pl_test_notes_rows(void) {
    notes_select();
    char *result=pl_db_rows("<bound-notes>","notes");
    active_cap=NULL;
    return result;
}
int64_t pl_test_notes_keep(const char *json) {
    notes_select();
    int64_t result=pl_db_keep("<bound-notes>","notes",json);
    active_cap=NULL;
    return result;
}

#endif

#include "workspace_cache.h"

#include "db_page.h"
