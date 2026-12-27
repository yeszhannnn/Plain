/* MySQL and MariaDB through their own client library, loaded when first used; part of the db translation unit.
 * The declarations below are the ones MySQL 8 and later and MariaDB's Connector/C share; option numbers differ. */
#ifndef PL_MYSQL_H
#define PL_MYSQL_H

typedef struct MYSQL MYSQL;
typedef struct MYSQL_STMT MYSQL_STMT;
typedef struct MYSQL_RES MYSQL_RES;
typedef struct {
    char *name, *org_name, *table, *org_table, *db, *catalog, *def;
    unsigned long length, max_length;
    unsigned name_length, org_name_length, table_length, org_table_length, db_length, catalog_length, def_length;
    unsigned flags, decimals, charsetnr;
    int type;
    void *extension;
} MyField;
typedef struct {
    unsigned long *length;
    char *is_null;
    void *buffer;
    char *error;
    unsigned char *row_ptr;
    void (*store)(void), (*fetch)(void), (*skip)(void);
    unsigned long buffer_length, offset, length_value;
    unsigned number, pack_length;
    int type;
    char error_value, is_unsigned, long_data_used, is_null_value;
    void *extension;
} MyBind;
typedef struct {
    unsigned year, month, day, hour, minute, second;
    unsigned long micro;
    char neg;
    int kind, zone;
} MyTime;
/* a long is 4 bytes on Windows and 8 elsewhere */
_Static_assert(sizeof(MyBind) == (sizeof(long) == 4 ? 104 : 112) && sizeof(MyField) == (sizeof(long) == 4 ? 120 : 128),
               "MySQL's structures on a 64-bit computer");

enum { MY_FLOAT = 4, MY_DOUBLE = 5, MY_TIMESTAMP = 7, MY_LONGLONG = 8, MY_DATE = 10, MY_TIME = 11, MY_DATETIME = 12,
       MY_YEAR = 13, MY_BIT = 16, MY_JSON = 245, MY_DECIMAL = 246, MY_BLOB = 252, MY_STRING = 254 };

static struct {
    int (*start)(int, char **, char **);
    unsigned long (*version)(void);
    MYSQL *(*init)(MYSQL *);
    int (*options)(MYSQL *, int, const void *);
    MYSQL *(*connect)(MYSQL *, const char *, const char *, const char *, const char *, unsigned, const char *, unsigned long);
    void (*close)(MYSQL *);
    const char *(*error)(MYSQL *);
    int (*query)(MYSQL *, const char *);
    int (*ping)(MYSQL *);
    signed char (*reset)(MYSQL *);
    MYSQL_STMT *(*stmt)(MYSQL *);
    int (*prepare)(MYSQL_STMT *, const char *, unsigned long);
    unsigned long (*params)(MYSQL_STMT *);
    char (*bind)(MYSQL_STMT *, MyBind *);
    int (*execute)(MYSQL_STMT *);
    MYSQL_RES *(*meta)(MYSQL_STMT *);
    char (*bind_result)(MYSQL_STMT *, MyBind *);
    int (*store)(MYSQL_STMT *);
    int (*fetch)(MYSQL_STMT *);
    int (*column)(MYSQL_STMT *, MyBind *, unsigned, unsigned long);
    char (*stmt_close)(MYSQL_STMT *);
    const char *(*stmt_error)(MYSQL_STMT *);
    unsigned (*stmt_errno)(MYSQL_STMT *);
    unsigned (*columns)(MYSQL_RES *);
    MyField *(*fields)(MYSQL_RES *);
    void (*free)(MYSQL_RES *);
    const char *(*cipher)(MYSQL *);
} my;

static pthread_once_t my_once = PTHREAD_ONCE_INIT;
static int my_ready, my_maria;

static void my_load(void) {
    static const char *const libs[] = {"libmysqlclient.so.24", "libmysqlclient.so.21", "libmariadb.so.3", "libmysqlclient.so",
                                       "libmysqlclient.24.dylib", "libmysqlclient.dylib", "libmariadb.3.dylib",
                                       "/opt/homebrew/opt/mysql-client/lib/libmysqlclient.dylib",
                                       "/opt/homebrew/opt/mariadb-connector-c/lib/libmariadb.dylib",
                                       "libmariadb.dll", "libmysql.dll", NULL};
    static const char *const names[] = {
        "mysql_server_init", "mysql_get_client_version", "mysql_init", "mysql_options", "mysql_real_connect", "mysql_close",
        "mysql_error", "mysql_query", "mysql_ping", "mysql_reset_connection", "mysql_stmt_init", "mysql_stmt_prepare",
        "mysql_stmt_param_count", "mysql_stmt_bind_param", "mysql_stmt_execute", "mysql_stmt_result_metadata",
        "mysql_stmt_bind_result", "mysql_stmt_store_result", "mysql_stmt_fetch", "mysql_stmt_fetch_column", "mysql_stmt_close",
        "mysql_stmt_error", "mysql_stmt_errno", "mysql_num_fields", "mysql_fetch_fields", "mysql_free_result",
        "mysql_get_ssl_cipher", NULL,
    };
    if (!pl_load_functions(libs, names, (void **)&my)) return;
    unsigned long version = my.version();
    my_maria = version >= 100000 || version < 50000;
    my_ready = (my_maria || version >= 80000) && !my.start(0, NULL, NULL);
}

static int my_selected(const char *db) {
    return !strncmp(db, "mysql://", 8) || !strncmp(db, "mariadb://", 10);
}

static _Noreturn void my_error(MYSQL *conn, MYSQL_STMT *st, const char *message, const QueryTrace *trace) {
    char text[2048];
    snprintf(text, sizeof text, "%s", nz(message));
    size_t len = strlen(text);
    while (len && text[len - 1] == '.') text[--len] = 0;
    if (st) my.stmt_close(st);
    if (conn) my.close(conn);
    query_trace_end(trace, 1);
    pl_fail_kind("database", "The database said: %s.", text);
}

/* the part of an address up to `end`, with %40 as @ */
static char *my_part(const char *from, const char *end) {
    char *out = pl_alloc_text((int64_t)(end - from) + 1), *to = out;
    for (const char *p = from; p < end; p++) {
        unsigned two;
        char hex[3] = {0};
        if (*p == '%' && end - p > 2 && isxdigit((unsigned char)p[1]) && isxdigit((unsigned char)p[2])) {
            hex[0] = p[1], hex[1] = p[2];
            two = (unsigned)strtoul(hex, NULL, 16);
            *to++ = (char)two;
            p += 2;
        } else *to++ = *p;
    }
    *to = 0;
    return out;
}

static const char MY_ADDRESS[] = "Write the address like mysql://user@host/database, with ssl-mode (disabled, required or "
                                 "verify_identity), ssl-ca and socket after a ? if they are needed";

/* mysql://user:password@host:3306/database?ssl-mode=required&ssl-ca=ca.pem&socket=/run/mysqld/mysqld.sock
 * A database on another computer is reached over TLS unless the address says ssl-mode=disabled. */
static MYSQL *my_connect(const char *db, const char **problem) {
    const char *p = strstr(db, "://") + 3, *rest = p + strcspn(p, "/?"), *at = NULL;
    for (const char *q = p; q < rest; q++) if (*q == '@') at = q;
    const char *user = NULL, *password = getenv("MYSQL_PWD"), *socket = NULL, *ca = NULL, *mode = "", *host, *name;
    unsigned port = 0;
    *problem = MY_ADDRESS;
    if (at) {
        const char *colon = memchr(p, ':', (size_t)(at - p));
        user = my_part(p, colon ? colon : at);
        if (colon) password = my_part(colon + 1, at);
        p = at + 1;
    }
    const char *end = rest;
    if (*p == '[') {                                    /* [::1] */
        const char *close = memchr(p, ']', (size_t)(rest - p));
        if (!close) return NULL;
        host = my_part(p + 1, close);
        p = close + 1;
        if (p < rest && *p != ':') return NULL;
    } else {
        const char *colon = memchr(p, ':', (size_t)(rest - p));
        end = colon ? colon : rest;
        host = my_part(p, end);
        p = end;
    }
    if (p < rest) {
        char *after;
        unsigned long n = strtoul(p + 1, &after, 10);
        if (after != rest || after == p + 1 || !n || n > 65535) return NULL;
        port = (unsigned)n;
    }
    const char *query = strchr(rest, '?');
    if (*rest == '/') rest++;
    name = my_part(rest, query ? query : rest + strlen(rest));
    if (!*name) return NULL;
    while (query && query[1]) {
        const char *key = query + 1, *stop = key + strcspn(key, "&"), *eq = memchr(key, '=', (size_t)(stop - key));
        if (!eq) return NULL;
        size_t n = (size_t)(eq - key);
        char *value = my_part(eq + 1, stop);
        if (n == 8 && (!strncmp(key, "ssl-mode", 8) || !strncmp(key, "ssl_mode", 8))) mode = value;
        else if (n == 6 && (!strncmp(key, "ssl-ca", 6) || !strncmp(key, "ssl_ca", 6))) ca = value;
        else if (n == 6 && !strncmp(key, "socket", 6)) socket = value;
        else return NULL;
        query = *stop ? stop : NULL;
    }
    int here = socket || !*host || !strcmp(host, "localhost") || !strcmp(host, "127.0.0.1") || !strcmp(host, "::1");
    int off = !strcasecmp(mode, "disabled"), sure = !strcasecmp(mode, "verify_identity"), on = sure || !strcasecmp(mode, "required");
    if (*mode && !off && !on) return NULL;
    if (!*mode && !here) on = 1;
    *problem = "Could not connect to MySQL";
    MYSQL *conn = my.init(NULL);
    if (!conn) return NULL;
    unsigned seconds = 5, no = 0;
    char yes = 1;
    my.options(conn, 0, &seconds);                      /* MYSQL_OPT_CONNECT_TIMEOUT */
    my.options(conn, 7, "utf8mb4");                     /* MYSQL_SET_CHARSET_NAME */
    my.options(conn, 3, "SET NAMES utf8mb4");           /* MYSQL_INIT_COMMAND: MariaDB doesn't know what MySQL's library asks */
    my.options(conn, 8, &no);                           /* MYSQL_OPT_LOCAL_INFILE: a server can't ask for this computer's files */
    if (ca) my.options(conn, my_maria ? 27 : 21, ca);   /* MYSQL_OPT_SSL_CA */
    if (my_maria) {
        if (on) my.options(conn, 38, &yes);             /* MYSQL_OPT_SSL_ENFORCE */
        if (sure) my.options(conn, 21, &yes);           /* MYSQL_OPT_SSL_VERIFY_SERVER_CERT */
    } else {
        int tls = off ? 1 : sure ? 5 : on ? 3 : 2;      /* disabled, verify identity, required, preferred */
        my.options(conn, 35, &tls);                     /* MYSQL_OPT_SSL_MODE */
        if (here) my.options(conn, 36, &yes);           /* MYSQL_OPT_GET_SERVER_PUBLIC_KEY, for a password without TLS */
    }
    if (my.connect(conn, *host ? host : NULL, user, password, name, port, socket, 0)) {
        if (!on || my.cipher(conn)) return conn;        /* MariaDB's library goes on without TLS if the server has none */
        *problem = "Could not connect to MySQL: the server doesn't offer TLS, and the address needs it";
        my.close(conn);
        return NULL;
    }
    static _Thread_local char said[600];                /* the server's words, which never hold the password */
    snprintf(said, sizeof said, "Could not connect to MySQL: %s", my.error(conn));
    *problem = said;
    my.close(conn);
    return NULL;
}

static void my_close(void *conn) { my.close(conn); }

static MYSQL *my_open(const char *db, const QueryTrace *trace) {
    pthread_once(&my_once, my_load);
    if (!my_ready) my_error(NULL, NULL, "This program reaches MySQL, which needs its client library, and this computer doesn't have it. "
                                        "Install it (on Ubuntu or Debian: sudo apt install libmariadb3)", trace);
    int idle = 0;
    MYSQL *conn;
    while ((conn = pool_take(db, &idle))) {
        if (!idle || !my.ping(conn)) return conn;
        my.close(conn);
    }
    const char *problem;
    conn = my_connect(db, &problem);
    if (!conn) my_error(NULL, NULL, problem, trace);
    return conn;
}

/* What a statement left in the session (a transaction, a lock, a setting) ends with it. The letters are part of the session
 * too: MariaDB goes back to its own, so they are said again. */
static void my_release(const char *db, MYSQL *conn) {
    if (my.reset(conn) || my.query(conn, "SET NAMES utf8mb4")) my.close(conn);
    else pool_put(db, conn, my_close);
}

static int my_healthy(const char *db) {
    const char *problem;
    pthread_once(&my_once, my_load);
    MYSQL *conn = my_ready ? my_connect(db, &problem) : NULL;
    if (!conn) return 0;
    int ok = !my.ping(conn);
    my.close(conn);
    return ok;
}

/* The statement, ready for its values; NULL for one that MySQL runs only as it is (create trigger), which ran already. */
static MYSQL_STMT *my_prepare(MYSQL *conn, const char *sql, int64_t values, const QueryTrace *trace) {
    MYSQL_STMT *st = my.stmt(conn);
    if (!st) my_error(conn, NULL, "MySQL could not prepare the statement", trace);
    if (!my.prepare(st, sql, (unsigned long)strlen(sql))) return st;
    if (my.stmt_errno(st) != 1295 || values) my_error(conn, st, my.stmt_error(st), trace);   /* ER_UNSUPPORTED_PS */
    my.stmt_close(st);
    if (my.query(conn, sql)) my_error(conn, NULL, my.error(conn), trace);
    return NULL;
}

static void my_float(Buf *b, float x) {
    char text[32];
    for (int digits = 6; digits < 10; digits++) {
        snprintf(text, sizeof text, "%.*g", digits, (double)x);
        if (strtof(text, NULL) == x) break;
    }
    json_float(b, strtod(text, NULL));
}

static void my_moment(Buf *b, const MyTime *t, int type) {
    char text[64], part[16] = "";
    if (t->micro) snprintf(part, sizeof part, ".%06lu", t->micro);
    if (type == MY_TIME)
        snprintf(text, sizeof text, "%s%02u:%02u:%02u%s", t->neg ? "-" : "", t->day * 24 + t->hour, t->minute, t->second, part);
    else if (type == MY_DATE)
        snprintf(text, sizeof text, "%04u-%02u-%02u", t->year, t->month, t->day);
    else
        snprintf(text, sizeof text, "%04u-%02u-%02u %02u:%02u:%02u%s", t->year, t->month, t->day, t->hour, t->minute, t->second, part);
    json_text(b, text);
}

typedef union {
    int64_t n;
    double d;
    float f;
    MyTime t;
    unsigned char bits[8];
} MyValue;

/* How a column is fetched: whole numbers, decimals and times as themselves, any other as its text. */
static int my_fetched_as(const MyField *f) {
    switch (f->type) {
    case 1: case 2: case 3: case MY_LONGLONG: case 9: case MY_YEAR: return MY_LONGLONG;
    case MY_FLOAT: case MY_DOUBLE: case MY_DATE: case MY_TIME: return f->type;
    case MY_TIMESTAMP: case MY_DATETIME: return MY_DATETIME;
    case MY_BIT: return MY_BLOB;
    default: return MY_STRING;
    }
}

static void my_value(Buf *b, MYSQL *conn, MYSQL_STMT *st, const MyField *f, const MyValue *v, unsigned long length, unsigned col,
                     const QueryTrace *trace) {
    char number[32];
    switch (my_fetched_as(f)) {
    case MY_LONGLONG:
        snprintf(number, sizeof number, f->flags & 32 ? "%llu" : "%lld", (long long)v->n);
        buf_puts(b, number);
        return;
    case MY_FLOAT: my_float(b, v->f); return;
    case MY_DOUBLE: json_float(b, v->d); return;
    case MY_DATE: case MY_TIME: case MY_DATETIME: my_moment(b, &v->t, my_fetched_as(f)); return;
    case MY_BLOB: {
        uint64_t n = 0;
        for (unsigned long i = 0; i < length && i < 8; i++) n = n << 8 | v->bits[i];
        snprintf(number, sizeof number, "%llu", (unsigned long long)n);
        buf_puts(b, number);
        return;
    }
    }
    int exact = f->type == MY_DECIMAL || f->type == 0;
    if (!exact && f->type != MY_JSON && f->charsetnr == 63) { buf_puts(b, "null"); return; }    /* bytes, as from SQLite */
    char *text = malloc(length + 1);
    MyBind bind = {0};
    bind.type = MY_STRING, bind.buffer = text, bind.buffer_length = length + 1, bind.length = &length;
    if (!text || (length && my.column(st, &bind, col, 0))) {
        free(text);
        my_error(conn, st, "MySQL could not read a value", trace);
    }
    text[length] = 0;
    if (f->type == MY_JSON || (exact && pg_json_number(text))) buf_puts(b, text);
    else json_text(b, text);
    free(text);
}

/* The rows of a statement that ran, as Plain's JSON; ends the statement. */
static char *my_result(MYSQL *conn, MYSQL_STMT *st, const QueryTrace *trace) {
    Buf b = {0};
    buf_putc(&b, '[');
    MYSQL_RES *meta = my.meta(st);
    if (meta) {
        unsigned n = my.columns(meta);
        MyField *fields = my.fields(meta);
        MyBind *binds = calloc(n, sizeof *binds);
        MyValue *values = calloc(n, sizeof *values);
        unsigned long *lengths = calloc(n, sizeof *lengths);
        char *nulls = calloc(n, 1);
        int state = 1;
        for (unsigned i = 0; binds && values && lengths && nulls && i < n; i++) {
            binds[i].type = my_fetched_as(&fields[i]);
            binds[i].buffer = &values[i];
            binds[i].buffer_length = binds[i].type == MY_STRING ? 0 : sizeof values[i];
            binds[i].is_unsigned = (fields[i].flags & 32) != 0;
            binds[i].length = &lengths[i];
            binds[i].is_null = &nulls[i];
        }
        if (binds && values && lengths && nulls && !my.bind_result(st, binds) && !my.store(st))
            for (int row = 0; (state = my.fetch(st)) == 0 || state == 101; row++) {      /* 101: a text is longer than 0 letters */
                buf_puts(&b, row ? ", {" : "{");
                for (unsigned i = 0; i < n; i++) {
                    if (i) buf_puts(&b, ", ");
                    json_text(&b, fields[i].name);
                    buf_puts(&b, ": ");
                    if (nulls[i]) buf_puts(&b, "null");
                    else my_value(&b, conn, st, &fields[i], &values[i], lengths[i], i, trace);
                }
                buf_putc(&b, '}');
            }
        free(binds), free(values), free(lengths), free(nulls);
        my.free(meta);
        if (state != 100) my_error(conn, st, my.stmt_error(st), trace);                  /* MYSQL_NO_DATA: the end */
    }
    buf_putc(&b, ']');
    my.stmt_close(st);
    return buf_take(&b);
}

static char *my_query(const char *db, const char *sql, List *values, const char *descs, const QueryTrace *trace) {
    MYSQL *conn = my_open(db, trace);
    int64_t supplied = pl_list_len(values);
    MYSQL_STMT *st = my_prepare(conn, sql, supplied, trace);
    if (!st) {
        my.close(conn);                                 /* its answer, if it has one, was not read */
        return pl_strdup("[]");
    }
    if (supplied != (int64_t)my.params(st)) {
        char wrong[128];
        snprintf(wrong, sizeof wrong, "The statement has %lu question marks and %lld values", my.params(st), (long long)supplied);
        my_error(conn, st, wrong, trace);
    }
    if (supplied) {
        MyBind *binds = calloc((size_t)supplied, sizeof *binds);
        MyValue *kept = calloc((size_t)supplied, sizeof *kept);
        char (*money)[64] = calloc((size_t)supplied, sizeof *money);
        const char *d = descs;
        for (int64_t i = 0; binds && kept && money && i < supplied; i++) {
            int64_t v = values->items[i];
            binds[i].buffer = &kept[i];
            binds[i].type = MY_LONGLONG;
            kept[i].n = *d == 'b' ? v != 0 : v;
            if (*d == 'f') binds[i].type = MY_DOUBLE;       /* the same 8 bytes */
            else if (*d == 's' || *d == 'C') {
                char *text = *d == 's' ? (char *)nz((const char *)(intptr_t)v) : money[i];
                if (*d == 'C') pg_money(text, sizeof money[i], v, d);
                binds[i].type = *d == 's' ? MY_STRING : MY_DECIMAL;
                binds[i].buffer = text;
                binds[i].buffer_length = binds[i].length_value = (unsigned long)strlen(text);
            }
            d = pl_skip_desc(d);
            if (*d == ',') d++;
        }
        int failed = !binds || !kept || !money || my.bind(st, binds) || my.execute(st);
        free(binds), free(kept), free(money);
        if (failed) my_error(conn, st, my.stmt_error(st), trace);
    } else if (my.execute(st)) my_error(conn, st, my.stmt_error(st), trace);
    char *rows = my_result(conn, st, trace);
    my_release(db, conn);
    return rows;
}

/* ── lists an app keeps: a row of JSON for each thing, like in PostgreSQL ── */

static char *my_identifier(const char *table) {
    size_t letters = 0;
    for (const char *p = table; *p; p++) letters += ((unsigned char)*p & 0xC0) != 0x80;
    if (letters < 1 || letters > 64) my_error(NULL, NULL, "A MySQL collection name must be 1 to 64 letters", NULL);
    Buf b = {0};
    buf_putc(&b, '`');
    for (const char *p = table; *p; p++) {
        if (*p == '`') buf_putc(&b, '`');
        buf_putc(&b, *p);
    }
    buf_putc(&b, '`');
    return buf_take(&b);
}

/* one statement with one text for each ?; 0, or the number of MySQL's error with the statement still open */
static unsigned my_run(MYSQL *conn, const char *sql, const char *text, MYSQL_STMT **left) {
    MYSQL_STMT *st = my.stmt(conn);
    if (!st) my_error(conn, NULL, "MySQL could not prepare the statement", NULL);
    *left = st;
    MyBind bind = {0};
    bind.type = MY_STRING, bind.buffer = (void *)text;
    bind.buffer_length = bind.length_value = (unsigned long)strlen(nz(text));
    if (my.prepare(st, sql, (unsigned long)strlen(sql)) || (text && my.bind(st, &bind)) || my.execute(st)) {
        unsigned code = my.stmt_errno(st);
        return code ? code : 1;
    }
    return 0;
}

static char *my_rows(const char *db, const char *table) {
    char *target = my_identifier(table);
    MYSQL *conn = my_open(db, NULL);
    MYSQL_STMT *st;
    Buf sql = {0};
    buf_puts(&sql, "SELECT _plain_row FROM ");
    buf_puts(&sql, target);
    buf_puts(&sql, " ORDER BY _order");
    unsigned code = my_run(conn, buf_take(&sql), NULL, &st);
    if (code == 1146) {                                 /* no such table: a new list */
        my.stmt_close(st);
        pool_put(db, conn, my_close);
        return pl_strdup("");
    }
    if (code) my_error(conn, st, my.stmt_error(st), NULL);
    Buf b = {0};
    buf_putc(&b, '[');
    unsigned long length = 0;
    char null = 0, none[1];
    MyBind bind = {0};
    bind.type = MY_STRING, bind.buffer = none, bind.length = &length, bind.is_null = &null;
    int state = my.bind_result(st, &bind) || my.store(st);
    for (int row = 0; !state && ((state = my.fetch(st)) == 0 || state == 101); row++) {
        char *text = malloc(length + 1);
        MyBind whole = {0};
        unsigned long read = 0;
        whole.type = MY_STRING, whole.buffer = text, whole.buffer_length = length + 1, whole.length = &read;
        if (!text || null || !length || my.column(st, &whole, 0, 0)) {
            free(text);
            my_error(conn, st, "Invalid MySQL collection row", NULL);
        }
        text[length] = 0;
        if (row) buf_puts(&b, ", ");
        buf_puts(&b, text);
        free(text);
        state = 0;
    }
    if (state != 100) my_error(conn, st, my.stmt_error(st), NULL);
    buf_putc(&b, ']');
    my.stmt_close(st);
    pool_put(db, conn, my_close);
    return buf_take(&b);
}

static int64_t my_keep(const char *db, const char *table, const char *json) {
    char *target = my_identifier(table);
    char remove[512], write[1024], create[512];
    snprintf(create, sizeof create, "CREATE TABLE IF NOT EXISTS %s (_order bigint PRIMARY KEY, _plain_row json NOT NULL) "
                                    "CHARACTER SET utf8mb4", target);
    snprintf(remove, sizeof remove, "DELETE FROM %s WHERE _order > JSON_LENGTH(?)", target);
    snprintf(write, sizeof write, "INSERT INTO %s (_order, _plain_row) SELECT place, thing FROM JSON_TABLE(?, '$[*]' COLUMNS "
             "(place FOR ORDINALITY, thing JSON PATH '$')) AS incoming ON DUPLICATE KEY UPDATE _plain_row = incoming.thing", target);
    MYSQL *conn = my_open(db, NULL);
    for (int again = 0;; again++) {
        MYSQL_STMT *st;
        if (my.query(conn, "START TRANSACTION")) my_error(conn, NULL, my.error(conn), NULL);
        unsigned code = my_run(conn, remove, json, &st);
        if (code == 1146 && !again) {
            my.stmt_close(st);
            if (my.query(conn, "ROLLBACK") || my.query(conn, create)) my_error(conn, NULL, my.error(conn), NULL);
            continue;
        }
        if (code) my_error(conn, st, my.stmt_error(st), NULL);
        my.stmt_close(st);
        if (my_run(conn, write, json, &st)) my_error(conn, st, my.stmt_error(st), NULL);
        my.stmt_close(st);
        if (my.query(conn, "COMMIT")) my_error(conn, NULL, my.error(conn), NULL);
        break;
    }
    pool_put(db, conn, my_close);
    return 0;
}
#endif
