/* Optional native MySQL 8 query preview. Kept collections are not supported. */
#ifndef PL_MYSQL_PREVIEW_H
#define PL_MYSQL_PREVIEW_H
static int my_selected(const char *db) {
    const char *prefix = "mysql://";
    for (size_t i = 0; i < 8; i++) {
        unsigned char c = (unsigned char)db[i];
        if (c >= 'A' && c <= 'Z') c = (unsigned char)(c + ('a' - 'A'));
        if (c != (unsigned char)prefix[i]) return 0;
    }
    return 1;
}

#ifdef PLAIN_MYSQL_PREVIEW
#include <mysql/mysql.h>
#include "mysql_datetime.h"
#if MYSQL_VERSION_ID < 80000 || MYSQL_VERSION_ID >= 80100
#error "MySQL preview requires official MySQL 8.0 client headers"
#endif
/* The public MYSQL_BIND/MYSQL_FIELD layouts come from the genuine headers. */
#define MY_FUNCTIONS(X) \
 X(mysql_get_client_version) X(mysql_server_init) X(mysql_thread_init) X(mysql_thread_end) X(mysql_init) X(mysql_options) X(mysql_real_connect) X(mysql_autocommit) X(mysql_close) \
 X(mysql_stmt_init) X(mysql_stmt_prepare) X(mysql_stmt_param_count) X(mysql_stmt_bind_param) X(mysql_stmt_execute) \
 X(mysql_stmt_result_metadata) X(mysql_stmt_field_count) X(mysql_num_fields) X(mysql_fetch_fields) \
 X(mysql_stmt_bind_result) X(mysql_stmt_fetch) X(mysql_stmt_fetch_column) X(mysql_stmt_errno) \
 X(mysql_stmt_sqlstate) X(mysql_stmt_close) X(mysql_free_result)
#define MY_SLOT(fn) __typeof__(&fn) fn;
static struct { MY_FUNCTIONS(MY_SLOT) } my;
#undef MY_SLOT
static pthread_once_t my_once = PTHREAD_ONCE_INIT;
static int my_ready;
static void my_load(void) {
    const char *const libs[] = {"libmysqlclient.so.21", NULL};
#define MY_NAME(fn) #fn,
    const char *const names[] = { MY_FUNCTIONS(MY_NAME) NULL };
#undef MY_NAME
    my_ready = pl_load_functions(libs,names,(void **)&my);
    /* Never use this ABI against MariaDB or a different MySQL major. */
    if (my_ready && (my.mysql_get_client_version()/100 != MYSQL_VERSION_ID/100 || my.mysql_server_init(0,NULL,NULL))) my_ready = 0;
}
#undef MY_FUNCTIONS

/* Deliberately small URI form; connection secrets come only from explicit
 * runtime environment configuration, never from the URI. */
static const char *my_db_name(const char *db) {
    if (strncmp(db,"mysql:///",9)) return NULL;
    const char *name=db+9;
    size_t n=strlen(name);
    if (!n || n>64) return NULL;
    for (size_t i=0;i<n;i++)
        if (!((name[i]>='a'&&name[i]<='z')||(name[i]>='A'&&name[i]<='Z') ||
              (name[i]>='0'&&name[i]<='9')||name[i]=='_')) return NULL;
    return name;
}
static int my_numeric(enum enum_field_types t) {
    switch (t) {
    case MYSQL_TYPE_DECIMAL: case MYSQL_TYPE_NEWDECIMAL:
    case MYSQL_TYPE_TINY: case MYSQL_TYPE_SHORT: case MYSQL_TYPE_LONG:
    case MYSQL_TYPE_LONGLONG: case MYSQL_TYPE_INT24: case MYSQL_TYPE_YEAR:
    case MYSQL_TYPE_FLOAT: case MYSQL_TYPE_DOUBLE: return 1;
    default: return 0;
    }
}
typedef struct {
    MYSQL *conn; MYSQL_STMT *stmt; MYSQL_RES *metadata;
    int thread_initialized;
    MYSQL_BIND *in, *out;
    char (*money)[64];
    double *numbers;
    unsigned long *lengths;
    bool *nulls, *errors;
    char *cell;
} MyQuery;
static void my_cleanup(MyQuery *q) {
    if (q->metadata) my.mysql_free_result(q->metadata);
    if (q->stmt) my.mysql_stmt_close(q->stmt);
    free(q->cell); free(q->in); free(q->out); free(q->money); free(q->numbers);
    free(q->lengths); free(q->nulls); free(q->errors);
    if (q->conn) my.mysql_close(q->conn);
    if (q->thread_initialized) my.mysql_thread_end();
}
static _Noreturn void my_fail(MyQuery *q,const QueryTrace *trace,const char *reason) {
    /* Driver diagnostic text may contain SQL, values or identifying details.
     * SQLSTATE/code preserve diagnosis without serializing those contents. */
    char detail[160];
    unsigned code=q->stmt?my.mysql_stmt_errno(q->stmt):0;
    const char *state=q->stmt?my.mysql_stmt_sqlstate(q->stmt):"";
    if (!state || strlen(state)!=5) state="";
    else for (int i=0;i<5;i++) if (!((state[i]>='A'&&state[i]<='Z') || (state[i]>='0'&&state[i]<='9'))) { state=""; break; }
    snprintf(detail,sizeof detail,"%s (MySQL %u, %.5s)",reason,code,state);
    my_cleanup(q);
    query_trace_end(trace,1);
    pl_fail_kind("database","The database said: %s.",detail);
}
static char *my_query(const char *db,const char *sql,List *values,const char *descs,const QueryTrace *trace) {
    MyQuery q={0};
    const char *name=my_db_name(db);
    if (!name) my_fail(&q,trace,"Use mysql:///database with an ASCII database identifier");
    pthread_once(&my_once,my_load);
    if (!my_ready) my_fail(&q,trace,"MySQL 8 client library is unavailable");
    const char *host=getenv("PLAIN_MYSQL_HOST"), *socket=getenv("PLAIN_MYSQL_SOCKET");
    const char *user=getenv("PLAIN_MYSQL_USER"), *password=getenv("PLAIN_MYSQL_PASSWORD");
    const char *ca=getenv("PLAIN_MYSQL_CA"), *port_text=getenv("PLAIN_MYSQL_PORT");
    unsigned port=3306;
    int tcp=host&&*host;
    if (tcp == (socket&&*socket) || !user || !*user || (tcp && (!ca||!*ca)) ||
        (!tcp && port_text && *port_text))
        my_fail(&q,trace,"Configure one MySQL host with CA or local socket and a user");
    if (port_text && *port_text) {
        if (strlen(port_text)>5) my_fail(&q,trace,"Invalid MySQL port");
        port=0;
        for (const char *p=port_text;*p;p++) {
            if (*p<'0'||*p>'9'||port>6553) my_fail(&q,trace,"Invalid MySQL port");
            port=port*10+(unsigned)(*p-'0');
        }
        if (!port||port>65535) my_fail(&q,trace,"Invalid MySQL port");
    }
    if (my.mysql_thread_init()) my_fail(&q,trace,"Could not initialize MySQL client thread");
    q.thread_initialized=1;
    q.conn=my.mysql_init(NULL);
    if (!q.conn) my_fail(&q,trace,"Could not allocate MySQL client");
    unsigned timeout=5, no_local_infile=0;
    enum mysql_ssl_mode ssl_mode=tcp?SSL_MODE_VERIFY_IDENTITY:SSL_MODE_DISABLED;
    unsigned protocol=tcp?MYSQL_PROTOCOL_TCP:MYSQL_PROTOCOL_SOCKET;
    if (my.mysql_options(q.conn,MYSQL_SET_CHARSET_NAME,"utf8mb4") ||
        my.mysql_options(q.conn,MYSQL_OPT_CONNECT_TIMEOUT,&timeout) ||
        my.mysql_options(q.conn,MYSQL_OPT_READ_TIMEOUT,&timeout) ||
        my.mysql_options(q.conn,MYSQL_OPT_WRITE_TIMEOUT,&timeout) ||
        my.mysql_options(q.conn,MYSQL_OPT_LOCAL_INFILE,&no_local_infile) ||
        my.mysql_options(q.conn,MYSQL_OPT_PROTOCOL,&protocol) ||
        my.mysql_options(q.conn,MYSQL_OPT_SSL_MODE,&ssl_mode) ||
        (tcp && my.mysql_options(q.conn,MYSQL_OPT_SSL_CA,ca)))
        my_fail(&q,trace,"Could not configure MySQL client");
    if (!my.mysql_real_connect(q.conn,tcp?host:"localhost",user,password?password:"",name,port,tcp?NULL:socket,0))
        my_fail(&q,trace,"Could not connect to MySQL");
    if (my.mysql_autocommit(q.conn,1)) my_fail(&q,trace,"Could not enable MySQL autocommit");
    q.stmt=my.mysql_stmt_init(q.conn);
    if (!q.stmt || my.mysql_stmt_prepare(q.stmt,sql,strlen(sql)))
        my_fail(&q,trace,"Could not prepare MySQL statement");
    int64_t n=pl_list_len(values);
    if (n<0 || n>65535 || (unsigned long)n!=my.mysql_stmt_param_count(q.stmt))
        my_fail(&q,trace,"Incorrect number of MySQL parameters");
    if (n>0) {
        q.in=calloc((size_t)n,sizeof *q.in);
        q.money=calloc((size_t)n,sizeof *q.money);
        q.numbers=calloc((size_t)n,sizeof *q.numbers);
        if (!q.in || !q.money || !q.numbers) my_fail(&q,trace,"Could not allocate MySQL parameters");
    }
    const char *d=descs;
    for (int64_t i=0;i<n;i++) {
        MYSQL_BIND *b=&q.in[i];
        int64_t v=values->items[i];
        if (*d=='s') {
            b->buffer=(void *)nz((const char *)(intptr_t)v);
            b->buffer_type=MYSQL_TYPE_STRING; b->buffer_length=strlen(b->buffer);
        } else if (*d=='C') {
            pg_money(q.money[i],sizeof q.money[i],v,d);
            b->buffer=q.money[i]; b->buffer_type=MYSQL_TYPE_STRING;
            b->buffer_length=strlen(q.money[i]);
        } else {
            b->buffer_length=sizeof v;
            if (*d=='f') {
                memcpy(&q.numbers[i],&v,sizeof v);
                b->buffer=&q.numbers[i]; b->buffer_type=MYSQL_TYPE_DOUBLE;
            } else {
                b->buffer=&values->items[i]; b->buffer_type=MYSQL_TYPE_LONGLONG;
            }
        }
        d=pl_skip_desc(d); if (*d==',') d++;
    }
    if ((n && my.mysql_stmt_bind_param(q.stmt,q.in)) || my.mysql_stmt_execute(q.stmt))
        my_fail(&q,trace,"Could not execute MySQL statement");
    q.metadata=my.mysql_stmt_result_metadata(q.stmt);
    if (!q.metadata) {
        if (my.mysql_stmt_field_count(q.stmt)) my_fail(&q,trace,"Could not obtain MySQL result metadata");
        my_cleanup(&q); return pl_strdup("[]");
    }
    unsigned cols=my.mysql_num_fields(q.metadata);
    MYSQL_FIELD *fields=my.mysql_fetch_fields(q.metadata);
    q.out=calloc(cols,sizeof *q.out);
    q.lengths=calloc(cols,sizeof *q.lengths);
    q.nulls=calloc(cols,sizeof *q.nulls);
    q.errors=calloc(cols,sizeof *q.errors);
    if (!q.out||!q.lengths||!q.nulls||!q.errors||!fields)
        my_fail(&q,trace,"Could not allocate MySQL result columns");
    for (unsigned i=0;i<cols;i++) {
        q.out[i].buffer_type=MYSQL_TYPE_STRING;
        q.out[i].length=&q.lengths[i]; q.out[i].is_null=&q.nulls[i]; q.out[i].error=&q.errors[i];
    }
    if (my.mysql_stmt_bind_result(q.stmt,q.out)) my_fail(&q,trace,"Could not bind MySQL result columns");
    Buf output={0}; buf_putc(&output,'[');
    int first=1;
    while (1) {
        int rc=my.mysql_stmt_fetch(q.stmt);
        if (rc==MYSQL_NO_DATA) break;
        if (rc && rc!=MYSQL_DATA_TRUNCATED) my_fail(&q,trace,"Could not fetch MySQL row");
        buf_puts(&output,first?"{":", {"); first=0;
        for (unsigned i=0;i<cols;i++) {
            if (i) buf_puts(&output,", ");
            json_text(&output,fields[i].name); buf_puts(&output,": ");
            enum enum_field_types field_type=fields[i].type;
            int binary=(fields[i].charsetnr==63 &&
                (field_type==MYSQL_TYPE_STRING || field_type==MYSQL_TYPE_VAR_STRING || field_type==MYSQL_TYPE_VARCHAR ||
                 field_type==MYSQL_TYPE_BLOB || field_type==MYSQL_TYPE_TINY_BLOB || field_type==MYSQL_TYPE_MEDIUM_BLOB || field_type==MYSQL_TYPE_LONG_BLOB))
                || field_type==MYSQL_TYPE_BIT || field_type==MYSQL_TYPE_GEOMETRY;
            if (q.nulls[i] || binary) {
                buf_puts(&output,"null"); continue;
            }
            unsigned long len=q.lengths[i];
            if (len>16*1024*1024) my_fail(&q,trace,"MySQL column exceeds preview size limit");
            q.cell=malloc((size_t)len+1);
            if (!q.cell) my_fail(&q,trace,"Could not allocate MySQL cell");
            MYSQL_BIND b=q.out[i]; b.buffer=q.cell; b.buffer_length=len+1;
            bool cell_error=0; b.error=&cell_error;
            if (my.mysql_stmt_fetch_column(q.stmt,&b,i,0)||cell_error||q.lengths[i]!=len||q.nulls[i])
                my_fail(&q,trace,"Could not read MySQL cell");
            q.cell[len]=0;
            if (my_numeric(fields[i].type)) buf_puts(&output,pg_json_number(q.cell)?q.cell:"null");
            else if (memchr(q.cell,0,len)) my_fail(&q,trace,"Embedded NUL cannot be represented as Plain Text");
            else {
                char normalized[27];
                json_text(&output,my_datetime_text(&fields[i],q.cell,len,normalized));
            }
            free(q.cell); q.cell=NULL;
        }
        buf_putc(&output,'}');
    }
    buf_putc(&output,']'); my_cleanup(&q); return buf_take(&output);
}
#else
static char *my_query(const char *db,const char *sql,List *values,const char *descs,const QueryTrace *trace) {
    (void)db; (void)sql; (void)values; (void)descs;
    query_trace_end(trace,1);
    pl_fail_kind("database","MySQL preview requires PLAIN_MYSQL_PREVIEW=1.");
}
#endif
#endif
