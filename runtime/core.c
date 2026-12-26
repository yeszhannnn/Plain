/* Start-up, errors, printing, numbers, input and command-line arguments, work done at the same time. */
#define GC_THREADS
#include <errno.h>
#include <gc.h>
#include <pthread.h>
#include <math.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/time.h>
#if !defined(__wasi__) && !defined(_WIN32)
#include <sys/wait.h>
#endif
#ifdef _WIN32
#include <windows.h>
#define LOCALTIME(t, out) localtime_s((out), (t))
#else
#define LOCALTIME(t, out) localtime_r((t), (out))
#endif
#include <time.h>
#include <unistd.h>

#include "plain_rt.h"
#include "trace_runtime.h"

/* Native job and site workers use the same host processor count. */
long pl_runtime_cores(void) {
#ifdef _WIN32
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    return (long)si.dwNumberOfProcessors;
#else
    return sysconf(_SC_NPROCESSORS_ONLN);
#endif
}

/* Each thread has its own place in the program, its own "try" blocks and its own last error. */
_Thread_local int pl_line;
_Thread_local const char *pl_file = "";
void (*pl_debug_finished)(void), (*pl_debug_failed)(void), (*pl_debug_unwind)(int);
int (*pl_debug_depth)(void);
long long pl_shared_changes;

static int g_argc;
static char **g_argv;
static _Thread_local unsigned long long rng_state;

#if defined(__linux__) && !defined(__wasi__)
static pthread_t profile_main;
#endif

static _Thread_local int main_errors;

void pl_init(int argc, char **argv) {
    main_errors = 1;
    trace_adopt_environment();
#if defined(__linux__) && !defined(__wasi__)
    profile_main = pthread_self();
#endif
    GC_set_all_interior_pointers(1);   /* texts that grow in place are pointed to past their header */
    GC_INIT();
    g_argc = argc;
    g_argv = argv;
#ifdef __wasi__
    rng_state = (unsigned long long)time(NULL) ^ 0x9E3779B97F4A7C15ULL;
#else
    rng_state = (unsigned long long)time(NULL) ^ ((unsigned long long)getpid() << 32) ^ 0x9E3779B97F4A7C15ULL;
#endif
}

void pl_exit(void) {
    fflush(stdout);
    if (pl_debug_finished) pl_debug_finished();
    exit(0);
}

/* "try the following": a stack of places to jump back to when something goes wrong */
typedef struct Trap {
    jmp_buf jb;
    struct Trap *prev;
    int debug_depth;
    int change;         /* around "do the following as one change" */
} Trap;

static _Thread_local const char *error_kind = "failure";   /* what sort of thing went wrong; always a constant */
/* The garbage collector does not look into thread-local memory, so what a thread keeps there lives in
   memory it does look at: static memory for the main thread, uncollectable cells for the others. */
typedef struct {
    char *message;
    int64_t *payload;
    int line;
    const char *file;
    Trap *active;   /* root the chain of heap jump buffers, not just the error */
} Caught;
static Caught main_error = {.message = ""};
static _Thread_local Caught *error_cell;
/* Unregistered threads must never jump into another thread. As before,
   running authored code with GC roots requires pl_init or worker setup. */
static _Thread_local Caught local_error = {.message = ""};
#define caught (*(error_cell ? error_cell : main_errors ? &main_error : &local_error))
#define traps (caught.active)
#define last_error (caught.message)

void *pl_try_push(void) {
    Trap *t = GC_MALLOC(sizeof *t);
    t->prev = traps;
    t->debug_depth = pl_debug_depth ? pl_debug_depth() : 0;
    traps = t;
    return t->jb;
}

void *pl_try_push_change(void) {
    void *jb = pl_try_push();
    traps->change = 1;
    return jb;
}

void pl_try_pop(void) {
    if (traps) traps = traps->prev;
}

/* Whether the change made as one that ends here is in no other one. */
int pl_outer_change(void) {
    for (Trap *t = traps ? traps->prev : NULL; t; t = t->prev)
        if (t->change) return 0;
    return 1;
}

char *pl_error_text(void) { return last_error; }

static void fail_with(int64_t *payload, const char *kind, const char *fmt, va_list ap) __attribute__((noreturn));

static void fail_with(int64_t *payload, const char *kind, const char *fmt, va_list ap) {
    char msg[4096];
    vsnprintf(msg, sizeof msg, fmt, ap);
    if (traps) {
        Trap *t = traps;
        caught = (Caught){pl_strdup(msg), payload, pl_line, pl_file, t->prev};
        error_kind = kind;
        if (pl_debug_unwind) pl_debug_unwind(t->debug_depth);
        longjmp(t->jb, 1);
    }
    fflush(stdout);
    fprintf(stderr, "%s, line %d:\n%s\n", pl_file, pl_line, msg);
    if (pl_debug_failed) pl_debug_failed();
    exit(1);
}

void pl_fail(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(NULL, "failure", fmt, ap);
}

void pl_fail_kind(const char *kind, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(NULL, kind, fmt, ap);
}

char *pl_error_kind(void) { return (char *)error_kind; }

/* "fail with ... as "payment"" */
void pl_raise_kind(const char *text, const char *kind) { pl_fail_kind(nz(kind), "%s", nz(text)); }   /* kind: a constant */

void pl_raise(const char *text) { pl_fail("%s", nz(text)); }

/* the error that was caught goes on, as it was (after a change made as one was undone) */
static void propagate(int64_t *payload, const char *kind, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    fail_with(payload, kind, fmt, ap);
}

void pl_fail_again(void) { propagate(caught.payload, error_kind, "%s", last_error); }

/* The same, from a sentence of the handler: the error stays where it happened. */
void pl_fail_on(void) {
    pl_line = caught.line;
    pl_file = caught.file;
    pl_fail_again();
}

/* "f applied to x" where f was never given a function */
void pl_no_function(const char *what) { pl_fail_kind("function", "\"%s\" holds no function yet.", what); }

#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
#include <stddef.h>

/* No scanning of the Wasm stack or compiler locals. The compiler proves that
 * only the scalar result of this region survives; all allocation is private. */
typedef union WasmBlock WasmBlock;
union WasmBlock {
    max_align_t alignment;
    WasmBlock *next;
};
static WasmBlock *wasm_temporary;
static int wasm_region;

void pl_wasi_region_begin(void) {
    if (wasm_region || wasm_temporary) abort();
    wasm_region = 1;
}

void pl_wasi_region_end(void) {
    if (!wasm_region) abort();
    while (wasm_temporary) {
        WasmBlock *block = wasm_temporary;
        wasm_temporary = block->next;
        free(block);
    }
    wasm_region = 0;
}

static void *wasm_region_alloc(size_t size, int clear) {
    if (size > SIZE_MAX - sizeof(WasmBlock)) abort();
    WasmBlock *block = malloc(sizeof *block + size);
    if (!block) abort();
    block->next = wasm_temporary;
    wasm_temporary = block;
    return clear ? memset(block + 1, 0, size) : block + 1;
}
#endif

void *pl_alloc(int64_t n) {   /* 64-bit on every platform, as generated code calls it */
#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
    if (wasm_region) {
        if (n < 0 || (uint64_t)n > SIZE_MAX) abort();
        return wasm_region_alloc(n ? (size_t)n : 1, 1);
    }
#endif
    return GC_MALLOC(n ? (size_t)n : 1);
}
char *pl_alloc_text(size_t n) {
#if defined(__wasi__) && defined(PLAIN_WASI_REGIONS)
    if (wasm_region) return wasm_region_alloc(n ? n : 1, 0);
#endif
    return GC_MALLOC_ATOMIC(n ? n : 1);
}
const char *nz(const char *s) { return s ? s : ""; }

char *pl_strdup(const char *s) {
    s = nz(s);
    size_t n = strlen(s);
    char *p = pl_alloc_text(n + 1);
    memcpy(p, s, n + 1);
    return p;
}

/* ── growable text ── */

void buf_put(Buf *b, const char *s, size_t n) {
    if (b->n + n + 1 > b->cap) {
        size_t cap = (b->n + n + 1) * 2;
        char *p = pl_alloc_text(cap);
        if (b->p) memcpy(p, b->p, b->n);
        b->p = p;
        b->cap = cap;
    }
    memcpy(b->p + b->n, s, n);
    b->n += n;
    b->p[b->n] = 0;
}

void buf_putc(Buf *b, char c) { buf_put(b, &c, 1); }
void buf_puts(Buf *b, const char *s) { buf_put(b, nz(s), strlen(nz(s))); }

char *buf_take(Buf *b) {
    char *p = b->p ? b->p : pl_strdup("");
    b->p = NULL;
    b->n = b->cap = 0;
    return p;
}

static int is_space(char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }

/* parts of a line are joined with one space, except around spaces and before punctuation */
void buf_piece(Buf *b, const char *s) {
    if (!s || !*s) return;
    if (b->n && !is_space(b->p[b->n - 1]) && !strchr("([", b->p[b->n - 1]) && !is_space(s[0]) &&
        !strchr(".,!?;:)]", s[0]))
        buf_putc(b, ' ');
    buf_puts(b, s);
}

/* ── formatting values ── */

void pl_format_float(char *out, size_t size, double x) {
    snprintf(out, size, "%.12g", x);
    if (!strpbrk(out, ".eni")) strncat(out, ".0", size - strlen(out) - 1);
}

int pl_desc_boxed(const char *d) { return *d == 'i' || *d == 'f' || *d == 'b' || *d == 'C'; }

void *pl_box(int64_t v) {
    int64_t *p = GC_MALLOC_ATOMIC(sizeof(int64_t));
    *p = v;
    return p;
}

int64_t pl_unbox_or(void *box, int64_t otherwise) { return box ? *(int64_t *)box : otherwise; }

const char *pl_skip_desc(const char *d) {
    if (*d == 'L' || *d == '?') return pl_skip_desc(d + 1);
    if (*d == 'M') return pl_skip_desc(pl_skip_desc(d + 1));
    if (*d == 'K' || *d == 'C') return strchr(d, '.') + 1;
    return d + 1;
}

/* ── things of declared kinds: a row of slots, one per field ── */

static const Kind *kinds;
static int nkinds;

void pl_register_kinds(const Kind *table, int32_t n) {
    kinds = table;
    nkinds = n;
}

const Kind *pl_kind(const char *desc) { return &kinds[atoi(desc + 1)]; }
const Kind *pl_kind_at(int32_t id) { return &kinds[id]; }

int64_t *pl_obj_new(int32_t id) {
    const Kind *k = &kinds[id];
    int64_t *o = pl_alloc((k->nfields + 1) * sizeof(int64_t));
    o[0] = id;
    for (int i = 0; i < k->nfields; i++) o[i + 1] = pl_zero_slot(k->descs[i]);
    return o;
}

static int64_t *object(int64_t *o, int32_t id) {
    if (!o) pl_fail_kind("nothing", "There is no %s here: it is nothing.", kinds[id].name);
    return o;
}

int64_t pl_obj_get(int64_t *o, int32_t id, int32_t field) { return object(o, id)[field + 1]; }
void pl_obj_set(int64_t *o, int32_t id, int32_t field, int64_t v) { object(o, id)[field + 1] = v; }

/* "pet is a dog": the thing's kind is that kind or a kind of it */
int32_t pl_is_kind(int64_t *o, int32_t id) {
    for (int32_t k = o ? (int32_t)o[0] : -1; k >= 0; k = kinds[k].parent)
        if (k == id) return 1;
    return 0;
}

/* A typed handler matches the record itself, never a user-supplied string tag. */
int64_t *pl_catch_record(int32_t id) {
    if (!pl_is_kind(caught.payload, id)) {
        pl_line = caught.line;
        pl_file = caught.file;
        pl_fail_again();
    }
    return caught.payload;
}

/* "pet as a dog" */
int64_t *pl_as_kind(int64_t *o, int32_t id, const char *what) {
    if (!pl_is_kind(o, id)) {
        if (!o) pl_fail_kind("kind", "\"%s\" is nothing, not a %s.", what, kinds[id].name);
        pl_fail_kind("kind", "\"%s\" is a %s, not a %s.", what, kinds[o[0]].name, kinds[id].name);
    }
    return o;
}

char *pl_kind_name(int64_t *o) { return pl_strdup(o ? kinds[o[0]].name : "nothing"); }

static _Thread_local int format_depth;

const char *pl_format(Buf *b, int64_t v, const char *d) {
    char tmp[64];
    double x;
    switch (*d) {
    case 'i':
        snprintf(tmp, sizeof tmp, "%lld", (long long)v);
        buf_puts(b, tmp);
        return d + 1;
    case 'f':
        memcpy(&x, &v, sizeof x);
        pl_format_float(tmp, sizeof tmp, x);
        buf_puts(b, tmp);
        return d + 1;
    case 's':
        buf_puts(b, (const char *)(intptr_t)v);
        return d + 1;
    case 'b':
        buf_puts(b, v ? "true" : "false");
        return d + 1;
    case 'F':
        buf_puts(b, "function");
        return d + 1;
    case 'J':
        buf_puts(b, "background work");
        return d + 1;
    case 'R':
        pl_ratio_text(b, (Ratio *)(intptr_t)v);
        return d + 1;
    case 'C':
        pl_money_text(b, v, d);
        return pl_skip_desc(d);
    case '?':
        if (!v) buf_puts(b, "nothing");
        else pl_format(b, pl_desc_boxed(d + 1) ? *(int64_t *)(intptr_t)v : v, d + 1);
        return pl_skip_desc(d);
    case 'L': {
        List *l = (List *)(intptr_t)v;
        if (!l || l->len == 0) buf_puts(b, "nothing");
        for (int64_t i = 0; l && i < l->len; i++) {
            if (i) buf_puts(b, i == l->len - 1 ? " and " : ", ");
            pl_format(b, l->items[i], d + 1);
        }
        return pl_skip_desc(d);
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        const Kind *k = o ? &kinds[o[0]] : pl_kind(d);   /* the kind it really is */
        if (!o) buf_puts(b, "nothing");
        else if (format_depth >= 3) {
            buf_puts(b, k->name);
            buf_puts(b, " (...)");
        } else {
            format_depth++;
            buf_puts(b, k->name);
            buf_puts(b, " (");
            for (int i = 0; i < k->nfields; i++) {
                if (i) buf_puts(b, ", ");
                buf_puts(b, k->fields[i]);
                buf_puts(b, ": ");
                pl_format(b, o[i + 1], k->descs[i]);
            }
            buf_putc(b, ')');
            format_depth--;
        }
        return pl_skip_desc(d);
    }
    default: { /* 'M' */
        Map *m = (Map *)(intptr_t)v;
        const char *kd = d + 1, *vd = pl_skip_desc(kd);
        List *keys = m ? pl_map_keys(m) : NULL;
        if (!keys || keys->len == 0) buf_puts(b, "nothing");
        for (int64_t i = 0; keys && i < keys->len; i++) {
            if (i) buf_puts(b, ", ");
            pl_format(b, keys->items[i], kd);
            buf_puts(b, ": ");
            pl_format(b, pl_map_value_at(m, keys->items[i]), vd);
        }
        return pl_skip_desc(d);
    }
    }
}

char *pl_to_text(int64_t v, const char *desc) {
    Buf b = {0};
    pl_format(&b, v, desc);
    return buf_take(&b);
}

static Buf main_out, main_cat;   /* out: the line being said; cat: text being glued for "and then" values */
static _Thread_local Buf *cat_buf, *out_buf;
void (*pl_log_say)(const char *, int);
#define cat (*(cat_buf ? cat_buf : &main_cat))
#define said (*(out_buf ? out_buf : &main_out))

/* A thread that runs a site's rules: its own line being said, text being glued, error and random numbers, kept
   where the collector looks (it does not look into thread-local memory). */
void pl_thread_begin(const char *file) {
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    out_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    pl_file = file;
    pl_random_bytes(&rng_state, sizeof rng_state);
}

static void piece_value(Buf *b, int64_t v, const char *desc) {
    Buf tmp = {0};
    pl_format(&tmp, v, desc);
    buf_piece(b, tmp.p);
}

void pl_out_text(const char *s) { buf_piece(&said, s); }
void pl_out_value(int64_t v, const char *desc) { piece_value(&said, v, desc); }

void pl_out_int(int64_t v) {
    char tmp[32];
    snprintf(tmp, sizeof tmp, "%lld", (long long)v);
    buf_piece(&said, tmp);
}

void pl_out_float(double x) {
    char tmp[64];
    pl_format_float(tmp, sizeof tmp, x);
    buf_piece(&said, tmp);
}

void pl_out_print(void) {
    if (pl_log_say) pl_log_say(said.p ? said.p : "", pl_line);
    else {
#if !defined(__wasi__) && !defined(_WIN32)
        flockfile(stdout);
#endif
        fwrite(said.p ? said.p : "", 1, said.n, stdout);
        fputc('\n', stdout);
#if !defined(__wasi__) && !defined(_WIN32)
        funlockfile(stdout);
#endif
    }
    said.n = 0;
    if (said.p) said.p[0] = 0;
}

/* the text of the line being built, for replies; the buffer is reset */
char *pl_out_take(void) {
    char *s = pl_strdup(said.p ? said.p : "");
    said.n = 0;
    if (said.p) said.p[0] = 0;
    return s;
}

void pl_cat_begin(void) {
    cat.n = 0;
    if (cat.p) cat.p[0] = 0;
}

void pl_cat_text(const char *s) { buf_piece(&cat, s); }
void pl_cat_value(int64_t v, const char *desc) { piece_value(&cat, v, desc); }

void pl_cat_int(int64_t v) {
    char tmp[32];
    snprintf(tmp, sizeof tmp, "%lld", (long long)v);
    buf_piece(&cat, tmp);
}

void pl_cat_float(double x) {
    char tmp[64];
    pl_format_float(tmp, sizeof tmp, x);
    buf_piece(&cat, tmp);
}

char *pl_cat_end(void) { return pl_strdup(cat.p ? cat.p : ""); }

/* ── slots ── */

int pl_slot_equal(int64_t a, int64_t b, char kind) {
    if (kind == 'R') return pl_ratio_cmp((Ratio *)(intptr_t)a, (Ratio *)(intptr_t)b) == 0;
    if (kind == 'f') {
        double x, y;
        memcpy(&x, &a, sizeof x);
        memcpy(&y, &b, sizeof y);
        return x == y;
    }
    if (kind == 's') return strcmp(nz((const char *)(intptr_t)a), nz((const char *)(intptr_t)b)) == 0;
    return a == b;
}

int pl_slot_compare(int64_t a, int64_t b, char kind) {
    if (kind == 'R') return pl_ratio_cmp((Ratio *)(intptr_t)a, (Ratio *)(intptr_t)b);
    if (kind == 'f') {
        double x, y;
        memcpy(&x, &a, sizeof x);
        memcpy(&y, &b, sizeof y);
        return (x > y) - (x < y);
    }
    if (kind == 's') return strcmp(nz((const char *)(intptr_t)a), nz((const char *)(intptr_t)b));
    return (a > b) - (a < b);
}

int64_t pl_zero_slot(const char *desc) {
    switch (*desc) {
    case 's': return (int64_t)(intptr_t)pl_strdup("");
    case 'L': return (int64_t)(intptr_t)pl_list_of(desc + 1);
    case 'M': return (int64_t)(intptr_t)pl_map_new(desc[1] == 's');
    case 'R': return (int64_t)(intptr_t)pl_ratio_from_int(0);
    default: return 0; /* 0, 0.0 and false are all zero bits */
    }
}

/* ── numbers ── */

int64_t pl_div(int64_t a, int64_t b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    if (b == -1) return (int64_t)(0 - (uint64_t)a);
    return a / b;
}

int64_t pl_rem(int64_t a, int64_t b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    if (b == -1) return 0;
    return a % b;
}

int64_t pl_ipow(int64_t a, int64_t b) {
    if (b < 0) pl_fail_kind("math", "A whole number to a negative power is a fraction. Use a decimal, for example 2.0.");
    uint64_t r = 1, x = (uint64_t)a;
    while (b) {
        if (b & 1) r *= x;
        x *= x;
        b >>= 1;
    }
    return (int64_t)r;
}

double pl_fdiv(double a, double b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    return a / b;
}

double pl_fmod(double a, double b) {
    if (b == 0) pl_fail_kind("math", "Division by zero.");
    return fmod(a, b);
}

double pl_fpow(double a, double b) { return pow(a, b); }

double pl_sqrt(double x) {
    if (x < 0) pl_fail_kind("math", "I can't take the square root of a negative number.");
    return sqrt(x);
}

int64_t pl_round(double x) { return (int64_t)llround(x); }
int64_t pl_floor(double x) { return (int64_t)floor(x); }
int64_t pl_ceil(double x) { return (int64_t)ceil(x); }

/* "  -42 " is a whole number; up to 18 digits */
int pl_match_int(const char *s, int64_t *out) {
    s = nz(s);
    while (is_space(*s)) s++;
    const char *start = s;
    if (*s == '+' || *s == '-') s++;
    const char *digits = s;
    while (*s >= '0' && *s <= '9') s++;
    size_t n = s - digits;
    while (is_space(*s)) s++;
    if (*s || n == 0 || n > 18) return 0;
    if (out) *out = strtoll(start, NULL, 10);
    return 1;
}

/* "3", "-2.5"; digits are required on both sides of the point */
int pl_match_decimal(const char *s, double *out) {
    s = nz(s);
    while (is_space(*s)) s++;
    const char *start = s;
    if (*s == '+' || *s == '-') s++;
    const char *digits = s;
    while (*s >= '0' && *s <= '9') s++;
    if (s == digits) return 0;
    if (*s == '.') {
        const char *frac = ++s;
        while (*s >= '0' && *s <= '9') s++;
        if (s == frac) return 0;
    }
    const char *end = s;
    while (is_space(*s)) s++;
    if (*s) return 0;
    if (out) {
        char tmp[400];
        size_t n = end - start < 399 ? (size_t)(end - start) : 399;
        memcpy(tmp, start, n);
        tmp[n] = 0;
        *out = strtod(tmp, NULL);
    }
    return 1;
}

int64_t pl_text_to_int(const char *s) {
    int64_t v;
    if (!pl_match_int(s, &v)) pl_fail_kind("number", "\"%s\" is not a whole number.", nz(s));
    return v;
}

double pl_text_to_float(const char *s) {
    double v;
    if (!pl_match_decimal(s, &v)) pl_fail_kind("number", "\"%s\" is not a number.", nz(s));
    return v;
}

int32_t pl_text_is_number(const char *s) { return pl_match_decimal(s, NULL); }

int64_t pl_random(int64_t lo, int64_t hi) {
    if (hi < lo) {
        int64_t t = lo;
        lo = hi;
        hi = t;
    }
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    unsigned long long range = (unsigned long long)(hi - lo) + 1;
    return lo + (int64_t)(range ? rng_state % range : rng_state);
}

double pl_random_float(double lo, double hi) {
    rng_state ^= rng_state << 13;
    rng_state ^= rng_state >> 7;
    rng_state ^= rng_state << 17;
    return lo + (hi - lo) * ((double)(rng_state >> 11) * (1.0 / 9007199254740992.0));
}

double pl_log(double x) {
    if (x <= 0) pl_fail_kind("math", "I can't take the logarithm of zero or a negative number.");
    return log(x);
}

/* ── time ── */

int64_t *pl_obj_new(int32_t id);

int64_t *pl_now(int32_t moment) {
    static const char *days[] = {"Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"};
    time_t t = time(NULL);
    struct tm tm;
    LOCALTIME(&t, &tm);
    int64_t *o = pl_obj_new(moment);
    o[1] = tm.tm_year + 1900, o[2] = tm.tm_mon + 1, o[3] = tm.tm_mday;   /* o[0] is the kind */
    o[4] = tm.tm_hour, o[5] = tm.tm_min, o[6] = tm.tm_sec;
    o[7] = (int64_t)(intptr_t)days[(tm.tm_wday + 6) % 7];
    return o;
}

int64_t pl_timestamp(void) { return (int64_t)time(NULL); }

int64_t pl_millis(void) {
    struct timeval tv;
    gettimeofday(&tv, NULL);
    return (int64_t)tv.tv_sec * 1000 + tv.tv_usec / 1000;
}

/* "a new id": 16 letters of Crockford's base 32, 10 for the milliseconds since 1970 and 6 random (30 bits), so
 * ids sort by when they were made. Within one program each id is greater than the one before: one made in the
 * same millisecond takes the last random part plus one. */
static pthread_mutex_t id_lock = PTHREAD_MUTEX_INITIALIZER;
static int64_t id_ms, id_rnd = -1;

char *pl_new_id(const char *prefix) {
    static const char digits[] = "0123456789ABCDEFGHJKMNPQRSTVWXYZ";
    uint32_t r;
    pl_random_bytes(&r, sizeof r);
    int64_t ms = pl_millis();
    pthread_mutex_lock(&id_lock);
    if (ms > id_ms || id_rnd < 0) id_ms = ms, id_rnd = r & 0x3FFFFFFF;
    else if (++id_rnd > 0x3FFFFFFF) id_ms++, id_rnd = 0;
    ms = id_ms, r = (uint32_t)id_rnd;
    pthread_mutex_unlock(&id_lock);
    size_t n = strlen(nz(prefix));
    char *out = pl_alloc_text(n + 17);
    memcpy(out, nz(prefix), n);
    for (int i = 9; i >= 0; i--) out[n + i] = digits[ms & 31], ms >>= 5;
    for (int i = 15; i >= 10; i--) out[n + i] = digits[r & 31], r >>= 5;
    out[n + 16] = 0;
    return out;
}

/* ── the system: environment and other programs ── */

static int64_t exit_code;

char *pl_env(const char *name) { return pl_strdup(getenv(nz(name))); }

void pl_check_settings(const char **names, int32_t count) {
    Buf missing = {0};
    for (int32_t i = 0; i < count; i++) {
        const char *value = getenv(names[i]);
        if (value && *value) continue;
        buf_puts(&missing, missing.n ? ", " : "Missing settings: ");
        buf_puts(&missing, names[i]);
    }
    if (missing.n) {
        fprintf(stderr, "%s:\n%s.\n", pl_file, missing.p);
        if (pl_debug_failed) pl_debug_failed();
        exit(1);
    }
}

int32_t pl_secret_eq(const char *a, const char *b) {
    size_t n = strlen(a);
    if (n != strlen(b)) return 0;
    unsigned mismatch = 0;
    for (size_t i = 0; i < n; i++) mismatch |= (unsigned)(a[i] ^ b[i]);
    return mismatch == 0;
}
int64_t pl_exit_code(void) { return exit_code; }

#ifdef __wasi__
/* WebAssembly can't start other programs; "plain build --target wasm" refuses programs that do. */
int64_t pl_run(const char *cmd) { pl_fail("I couldn't run \"%s\".", nz(cmd)); }
char *pl_run_output(const char *cmd) { pl_fail("I couldn't run \"%s\".", nz(cmd)); }
#else
#ifdef _WIN32
static int64_t status_code(int status) { return status; }   /* Windows gives the exit code itself */
#else
static int64_t status_code(int status) { return WIFEXITED(status) ? WEXITSTATUS(status) : 1; }
#endif

int64_t pl_run(const char *cmd) {
    fflush(stdout);
    exit_code = status_code(system(nz(cmd)));
    return exit_code;
}

char *pl_run_output(const char *cmd) {
    fflush(stdout);
    FILE *p = popen(nz(cmd), "r");
    if (!p) pl_fail("I couldn't run \"%s\".", nz(cmd));
    Buf b = {0};
    char chunk[4096];
    size_t n;
    while ((n = fread(chunk, 1, sizeof chunk, p)) > 0) buf_put(&b, chunk, n);
    exit_code = status_code(pclose(p));
    return buf_take(&b);
}

#endif

/* ── input ── */

static char *read_answer(const char *prompt) {
    prompt = nz(prompt);
    size_t n = strlen(prompt);
    fputs(prompt, stdout);
    if (n && prompt[n - 1] != ' ' && prompt[n - 1] != '\n') fputc(' ', stdout);
    fflush(stdout);
    Buf b = {0};
    int c;
    while ((c = getchar()) != EOF && c != '\n') buf_putc(&b, (char)c);
    if (c == EOF && b.n == 0) pl_fail_kind("input", "There is no more input to read.");
    if (b.n && b.p[b.n - 1] == '\r') b.p[--b.n] = 0;
    return buf_take(&b);
}

char *pl_ask_text(const char *prompt) { return read_answer(prompt); }

int64_t pl_ask_int(const char *prompt) {
    int64_t v;
    for (;;) {
        if (pl_match_int(read_answer(prompt), &v)) return v;
        fputs("Please type a whole number.\n", stdout);
    }
}

double pl_ask_float(const char *prompt) {
    double v;
    for (;;) {
        if (pl_match_decimal(read_answer(prompt), &v)) return v;
        fputs("Please type a number.\n", stdout);
    }
}

List *pl_arguments(void) {
    List *l = pl_list_new();
    for (int i = 1; i < g_argc; i++) pl_list_add(l, (int64_t)(intptr_t)pl_strdup(g_argv[i]));
    return l;
}

/* ── "E for every x in L, at the same time": every item in its own thread, results in order ── */

typedef int64_t (*SlotFn)(void *env, int64_t item);

typedef struct {
    List *items;
    int64_t n;
    void *venv, *kenv;
    SlotFn vfn, kfn;          /* the value of an item; whether to keep it ("where"); either may be missing */
    int64_t *vals;
    char *keep;
    int64_t next, err_at;     /* the next item to work on; the first item that failed */
    char *err;
    int64_t *err_payload;
    const char *err_kind;
    int err_line, line;
    const char *err_file, *file;
    unsigned long long seed;
    pthread_mutex_t mu;
} Job;

/* No thread available: borrow this thread, not its error state. Both workers catch
 * failures locally and store them in the job before returning; the caller's traps
 * must be restored before pl_par_map or pl_job_wait propagates such a failure.
 * Keep the saved roots in this stack frame, outside the workers' setjmp frames. */
static void worker_inline(void *(*worker)(void *), void *job) {
    Caught *saved_cell = error_cell;
    const char *saved_kind = error_kind, *saved_file = pl_file;
    Buf *saved_cat = cat_buf;
    unsigned long long saved_rng = rng_state;
    int saved_line = pl_line, saved_depth = format_depth;

    /* The caller's chain stays rooted in its own cell while the worker borrows this thread. */
    error_kind = "failure";
    format_depth = 0;
    worker(job);   /* allocates and frees its own error_cell and cat_buf */

    error_cell = saved_cell;
    error_kind = saved_kind;
    cat_buf = saved_cat;
    rng_state = saved_rng;
    pl_line = saved_line;
    pl_file = saved_file;
    format_depth = saved_depth;
}

static void *par_worker(void *arg) {
    Job *j = arg;
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    rng_state = j->seed ^ (unsigned long long)(uintptr_t)cat_buf;
    for (;;) {
        int64_t i = __atomic_fetch_add(&j->next, 1, __ATOMIC_SEQ_CST);
        if (i >= j->n) break;
        if (i > __atomic_load_n(&j->err_at, __ATOMIC_SEQ_CST)) continue;   /* an earlier item failed */
        pl_line = j->line;
        pl_file = j->file;
        Trap t;
        t.prev = NULL;
        t.debug_depth = 0;
        traps = &t;
        if (setjmp(t.jb) == 0) {
            int64_t item = j->items->items[i];
            int64_t k = j->kfn ? j->kfn(j->kenv, item) : 1;
            j->keep[i] = (char)(k & 1);
            if (k & 1) j->vals[i] = j->vfn ? j->vfn(j->venv, item) : item;
        } else {
            pthread_mutex_lock(&j->mu);
            if (i < j->err_at) {
                __atomic_store_n(&j->err_at, i, __ATOMIC_SEQ_CST);
                j->err = last_error;
                j->err_payload = caught.payload;
                j->err_kind = error_kind;
                j->err_line = pl_line;
                j->err_file = pl_file;
            }
            pthread_mutex_unlock(&j->mu);
        }
        traps = NULL;
    }
    GC_FREE(cat_buf);
    GC_FREE(error_cell);
    cat_buf = NULL;
    error_cell = NULL;
    return NULL;
}

/* A pool job must not join map threads which can in turn wait on its pool. */
static _Thread_local int in_background;

List *pl_par_map(List *items, void *venv, SlotFn vfn, void *kenv, SlotFn kfn, const char *out_desc) {
    if (pl_debug_depth || in_background) {
        /* Keep nested work on this worker, in reference interpreter order. */
        List *out = pl_list_of(out_desc);
        int64_t count = items->len;
        for (int64_t i = 0; i < count; i++) {
            int64_t item = items->items[i];
            if (!kfn || (kfn(kenv, item) & 1))
                pl_list_add(out, vfn ? vfn(venv, item) : item);
        }
        return out;
    }
    Job *j = GC_MALLOC(sizeof *j);
    j->items = items;
    j->n = items->len;
    j->venv = venv, j->vfn = vfn, j->kenv = kenv, j->kfn = kfn;
    j->vals = GC_MALLOC((j->n ? j->n : 1) * sizeof(int64_t));
    j->keep = GC_MALLOC_ATOMIC(j->n ? j->n : 1);
    j->err_at = INT64_MAX;
    j->line = pl_line;
    j->file = pl_file;
    j->seed = rng_state ^ 0x9E3779B97F4A7C15ULL;
    pthread_mutex_init(&j->mu, NULL);
    long cores = pl_runtime_cores();
    int64_t nt = cores > 0 ? cores * 4 : 4;   /* waiting for the network is common: more threads than cores */
    if (nt > 64) nt = 64;
    if (nt > j->n) nt = j->n;
    pthread_t threads[64];
    int64_t started = 0;
    for (int64_t k = 0; k < nt; k++)
        if (pthread_create(&threads[started], NULL, par_worker, j) == 0) started++;
    if (j->n && !started) worker_inline(par_worker, j);      /* no threads to be had: do the work here */
    for (int64_t k = 0; k < started; k++) pthread_join(threads[k], NULL);
    pthread_mutex_destroy(&j->mu);
    if (j->err_at != INT64_MAX) {
        pl_line = j->err_line;
        pl_file = j->err_file;
        propagate(j->err_payload, j->err_kind, "%s", j->err);
    }
    List *out = pl_list_of(out_desc);
    for (int64_t i = 0; i < j->n; i++)
        if (j->keep[i]) pl_list_add(out, j->vals[i]);
    return out;
}

/* ── "E, in the background": bounded workers shared by the program ── */

typedef int64_t (*JobFn)(void *env);

#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
int pl_dbg_create(const char *, int);
void pl_dbg_run(int), pl_dbg_complete(int), pl_dbg_cancel(int), pl_dbg_wait(int, int), pl_dbg_inline(int, int);
#endif

typedef struct BgJob {
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    int debug_id;
#endif
    JobFn fn;
    void *env;
    struct BgJob *next, *prev;
    int queued, cancelled;
    int done, failed;
    /* While the job runs: where a cancelled one leaves to, the job this thread was already doing when it took
     * this one, the job it is doing for this one, and what it waits for now. */
    Trap *trap;
    struct BgJob *outer, *inner;
    struct BgJob *parent, *children, *younger, *older;   /* the job that started it, and the unfinished ones it started */
    int waiting, timed;
    struct timespec wake_at;
    pthread_cond_t *wake;
    int64_t value;
    char *err;
    int64_t *err_payload;
    const char *err_kind, *err_file, *file;
    int err_line, line;
    unsigned long long seed;
    char traceparent[56];
} BgJob;

/* A scanned static queue roots pending jobs. Once dequeued the worker's stack
 * keeps a job alive. Finished jobs need only their callers' handles, even when
 * several callers wait on the same job. No per-handle pthread resources.
 *
 * PLAIN_WORKERS bounds the jobs that are working, not the threads: a job that
 * waits (for time to pass, for the network, for another job) gives its place
 * to the next one and takes a place again when it goes on. So waits never
 * hold up the queue; THREAD_LIMIT only bounds how many can wait at once. */
enum { THREAD_LIMIT = 1024 };
static pthread_mutex_t pool_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t pool_work = PTHREAD_COND_INITIALIZER;   /* idle threads wait for a job */
static pthread_cond_t pool_place = PTHREAD_COND_INITIALIZER;  /* jobs that go on wait for a place */
static pthread_cond_t pool_done = PTHREAD_COND_INITIALIZER;   /* those who asked for a result */
static pthread_once_t pool_once = PTHREAD_ONCE_INIT;
static BgJob *pool_head, *pool_tail;
static int pool_size, pool_threads, pool_idle, pool_running, pool_returning, pool_stopping;
static unsigned long long queue_limit, queue_waiting, queue_rejected;
static _Thread_local BgJob *working_on;   /* also on this thread's stack, which the collector looks at */

#if defined(CLOCK_MONOTONIC) && defined(_POSIX_CLOCK_SELECTION) && _POSIX_CLOCK_SELECTION >= 0 && !defined(_WIN32) && !defined(__wasi__)
#define PL_WAIT_CLOCK CLOCK_MONOTONIC
#else
#define PL_WAIT_CLOCK CLOCK_REALTIME
#endif

static void timed_cond(pthread_cond_t *cond) {
#if defined(CLOCK_MONOTONIC) && defined(_POSIX_CLOCK_SELECTION) && _POSIX_CLOCK_SELECTION >= 0 && !defined(_WIN32) && !defined(__wasi__)
    pthread_condattr_t attr;
    pthread_condattr_init(&attr);
    pthread_condattr_setclock(&attr, CLOCK_MONOTONIC);
    pthread_cond_init(cond, &attr);
    pthread_condattr_destroy(&attr);
#else
    pthread_cond_init(cond, NULL);
#endif
}

static struct timespec time_after(double ms) {
    struct timespec at;
    clock_gettime(PL_WAIT_CLOCK, &at);
    if (ms > 1e12) ms = 1e12;   /* some thirty years */
    double seconds = (double)(int64_t)(ms / 1000);
    at.tv_sec += (time_t)seconds;
    at.tv_nsec += (long)((ms - seconds * 1000) * 1e6);
    if (at.tv_nsec >= 1000000000) {
        at.tv_nsec -= 1000000000;
        at.tv_sec++;
    }
    return at;
}

static int time_reached(struct timespec at) {
    struct timespec now;
    clock_gettime(PL_WAIT_CLOCK, &now);
    return now.tv_sec > at.tv_sec || (now.tv_sec == at.tv_sec && now.tv_nsec >= at.tv_nsec);
}

void pl_job_queue_metrics(Buf *out) {
    /* Take one snapshot; do not walk the queue or format under pool_mu. */
    pthread_mutex_lock(&pool_mu);
    unsigned long long waiting = queue_waiting, rejected = queue_rejected;
    pthread_mutex_unlock(&pool_mu);
    char text[256];
    snprintf(text, sizeof text,
             "# TYPE plain_background_queue_length gauge\nplain_background_queue_length %llu\n"
             "# TYPE plain_background_rejections_total counter\nplain_background_rejections_total %llu\n",
             waiting, rejected);
    buf_puts(out, text);
}

static void run_job(BgJob *j) {
    PlTrace trace = {0};
    if (j->traceparent[0]) pl_trace_begin(&trace, PL_TRACE_JOB, j->traceparent);
    /* Debug mode runs jobs in the caller's error cell. Expose failures only at wait. */
    Caught saved_error = caught;
    const char *saved_kind = error_kind;
    int line = pl_line;
    const char *file = pl_file;
    Caught *cell = error_cell;
    Buf *buf = cat_buf;
    int background = in_background;
    Trap t;
    t.prev = traps;
    t.debug_depth = pl_debug_depth ? pl_debug_depth() : 0;
    t.change = 0;
    traps = &t;
    j->trap = &t;
    if (setjmp(t.jb) == 0) {
        j->value = j->fn(j->env);
    } else {
        if (cell != error_cell) {   /* left while this thread did another job for it: that one's cells */
            GC_FREE(error_cell);
            GC_FREE(cat_buf);
            error_cell = cell;
            cat_buf = buf;
            in_background = background;
        }
        j->failed = 1;
        j->err = last_error;
        j->err_payload = caught.payload;
        j->err_kind = error_kind;
        j->err_line = pl_line;
        j->err_file = pl_file;
    }
    j->trap = NULL;
    caught = saved_error;
    error_kind = saved_kind;
    traps = t.prev;
    pl_line = line;
    pl_file = file;
    pl_trace_end(&trace, j->failed);
}

static void *job_worker(void *arg) {
    BgJob *j = arg;
    cat_buf = GC_MALLOC_UNCOLLECTABLE(sizeof(Buf));
    error_cell = GC_MALLOC_UNCOLLECTABLE(sizeof *error_cell);
    *error_cell = (Caught){.message = ""};
    rng_state = j->seed ^ (unsigned long long)(uintptr_t)cat_buf;
    pl_line = j->line;
    pl_file = j->file;
    in_background++;
    run_job(j);
    in_background--;
    GC_FREE(cat_buf);
    GC_FREE(error_cell);
    cat_buf = NULL;
    error_cell = NULL;
    return NULL;
}

/* Only under pool_mu: dequeue and cancellation compete for the same transition. */
static void pool_unlink(BgJob *j) {
    if (j->prev) j->prev->next = j->next;
    else pool_head = j->next;
    if (j->next) j->next->prev = j->prev;
    else pool_tail = j->prev;
    j->next = j->prev = NULL;
    j->queued = 0;
    queue_waiting--;
}

/* Under pool_mu: it is no more its parent's unfinished job, and has none itself. */
static void part_family(BgJob *j) {
    if (j->parent) {
        if (j->younger) j->younger->older = j->older;
        else j->parent->children = j->older;
        if (j->older) j->older->younger = j->younger;
        j->parent = j->younger = j->older = NULL;
    }
    for (BgJob *child = j->children, *next; child; child = next) {
        next = child->older;
        child->parent = child->younger = child->older = NULL;
    }
    j->children = NULL;
}

/* Under pool_mu: the job has ended, unless it was cancelled while it waited. */
static void pool_finish(BgJob *j) {
    j->env = NULL;
    if (j->done) return;
    j->done = 1;
    part_family(j);
    pthread_cond_broadcast(&pool_done);
}

static void *pool_worker(void *unused);

/* Under pool_mu: a place may be free. A job that goes on after a wait comes first, then the queue. */
static void pool_next(void) {
    if (pool_stopping || pool_running >= pool_size) return;
    if (pool_returning) {
        pthread_cond_signal(&pool_place);
        return;
    }
    if (!pool_head) return;
    if (pool_idle) {
        pthread_cond_signal(&pool_work);
        return;
    }
    pthread_t thread;
    if (pool_threads < THREAD_LIMIT && pthread_create(&thread, NULL, pool_worker, NULL) == 0) {
        pthread_detach(thread);
        pool_threads++;
        pool_idle++;   /* on its way */
    }
}

/* Under pool_mu: this thread's job stops working for a while, and goes on. */
static void pool_leave(void) {
    pool_running--;
    pool_next();
}

static void pool_return(void) {
    pool_returning++;
    while (pool_running >= pool_size && !pool_stopping) pthread_cond_wait(&pool_place, &pool_mu);
    pool_returning--;
    pool_running++;
    pool_next();
}

/* The outermost cancelled job this thread is doing. */
static BgJob *cancelled_work(void) {
    BgJob *found = NULL;
    for (BgJob *j = working_on; j; j = j->outer)
        if (j->cancelled) found = j;
    return found;
}

/* Background work changes nothing outside itself, so one that was cancelled is simply left. */
static void leave_cancelled(void) {
    BgJob *j = working_on ? cancelled_work() : NULL;
    if (!j) return;
    last_error = "";
    traps = j->trap->prev;
    working_on = j;
    if (pl_debug_unwind) pl_debug_unwind(j->trap->debug_depth);
    longjmp(j->trap->jb, 1);
}

/* Around a call that waits for something outside the program. Between the two, the job holds no place and can
 * be cancelled; pl_wait_over does not come back to a job that was. */
void pl_wait_begins(void) {
    if (!working_on) return;
    pthread_mutex_lock(&pool_mu);
    working_on->waiting = 1;
    pool_leave();
    pthread_mutex_unlock(&pool_mu);
}

void pl_wait_ends(void) {
    if (!working_on) return;
    pthread_mutex_lock(&pool_mu);
    working_on->waiting = 0;
    if (cancelled_work()) pool_running++;   /* only to leave */
    else pool_return();
    pthread_mutex_unlock(&pool_mu);
}

int pl_wait_cancelled(void) {
    if (!working_on) return 0;
    pthread_mutex_lock(&pool_mu);
    int cancelled = cancelled_work() != NULL;
    pthread_mutex_unlock(&pool_mu);
    return cancelled;
}

void pl_wait_over(void) { leave_cancelled(); }

/* "wait 2 seconds" */
void pl_wait(double ms) {
    if (!(ms > 0)) return;
    fflush(stdout);
    if (!working_on) {
        struct timespec ts = {(time_t)(ms / 1000), (long)((ms - (double)(time_t)(ms / 1000) * 1000) * 1e6)};
        struct timespec remaining;
        while (nanosleep(&ts, &remaining) == -1 && errno == EINTR)
            ts = remaining;
        return;
    }
    BgJob *j = working_on;
    pthread_cond_t wake;
    timed_cond(&wake);
    pthread_mutex_lock(&pool_mu);
    j->wake = &wake;
    j->wake_at = time_after(ms);
    j->waiting = j->timed = 1;
    pool_leave();
    while (!cancelled_work() && !time_reached(j->wake_at)) pthread_cond_timedwait(&wake, &pool_mu, &j->wake_at);
    j->waiting = j->timed = 0;
    j->wake = NULL;
    if (cancelled_work()) pool_running++;   /* only to leave */
    else pool_return();
    pthread_mutex_unlock(&pool_mu);
    pthread_cond_destroy(&wake);
    leave_cancelled();
}

/* Under pool_mu. The work a cancelled job started was only for that job, so it stops the same way. */
static void cancel_waiting(BgJob *j) {
    if (j->done) return;
    BgJob *last = j;
    while (last->inner) last = last->inner;
    if (j->queued) {
        pool_unlink(j);
        j->env = NULL;
    } else if (!last->waiting || (last->timed && time_reached(last->wake_at))) return;
    for (BgJob *each = j; each; each = each->inner) {
        if (each->done) continue;
        each->cancelled = each->done = 1;
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        pl_dbg_cancel(each->debug_id);
#endif
    }
    if (last->wake) pthread_cond_signal(last->wake);
    pthread_cond_broadcast(&pool_done);
    for (BgJob *each = j; each; each = each->inner) {
        while (each->children) {
            BgJob *child = each->children;
            each->children = child->older;
            if (child->older) child->older->younger = NULL;
            child->parent = child->older = NULL;
            cancel_waiting(child);
        }
        part_family(each);
    }
}

/* "cancel pending job": work that waits, in the queue or for something else, stops there. Work that is working,
 * or that has ended, keeps its result; so does a wait whose time has passed, even if no thread saw it yet. */
void pl_job_cancel(void *job, const char *what) {
    BgJob *j = job;
    if (!j) pl_fail_kind("function", "\"%s\" holds no background work yet.", what);
    pthread_mutex_lock(&pool_mu);
    if (!pool_stopping) cancel_waiting(j);
    pthread_mutex_unlock(&pool_mu);
}

/* A worker does the job itself, on its own stack. Not under pool_mu. */
static void do_job(BgJob *j) {
    BgJob *outer = working_on;
    if (outer) {
        pthread_mutex_lock(&pool_mu);
        j->outer = outer;
        outer->inner = j;
        pthread_mutex_unlock(&pool_mu);
    }
    working_on = j;
    /* Fresh error slots, trap chain and formatting state for every job. */
    if (outer && pl_debug_depth) run_job(j);
    else worker_inline(job_worker, j);
    working_on = outer;
    pthread_mutex_lock(&pool_mu);
    if (outer) outer->inner = j->outer = NULL;
    pool_finish(j);
    pthread_mutex_unlock(&pool_mu);
}

static void *pool_worker(void *unused) {
    (void)unused;
    pthread_mutex_lock(&pool_mu);
    pool_idle--;
    while (!pool_stopping) {
        if (!pool_head || pool_running + pool_returning >= pool_size) {
            if (pool_idle >= pool_size) break;   /* it was started while others waited */
            pool_idle++;
            pthread_cond_wait(&pool_work, &pool_mu);
            pool_idle--;
            continue;
        }
        BgJob *j = pool_head;
        pool_unlink(j);
        pool_running++;
        pool_next();
        pthread_mutex_unlock(&pool_mu);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        pl_dbg_run(j->debug_id);
#endif
        do_job(j);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
        if (!j->cancelled) pl_dbg_complete(j->failed);
#endif
        j = NULL;
        pthread_mutex_lock(&pool_mu);
        pool_leave();
    }
    pool_threads--;
    pthread_mutex_unlock(&pool_mu);
    return NULL;
}

/* Process exit is not an implicit wait on ignored work: an outstanding read
 * could block forever. Wake idle detached workers, leaving synchronization
 * storage valid for any running worker until process teardown. */
static void pool_stop(void) {
    pthread_mutex_lock(&pool_mu);
    pool_stopping = 1;
    pool_head = pool_tail = NULL;
    queue_waiting = 0;
    pthread_cond_broadcast(&pool_work);
    pthread_mutex_unlock(&pool_mu);
}

static void pool_start(void) {
    const char *queue = getenv("PLAIN_QUEUE_LIMIT");
    if (queue && *queue && !queue[strspn(queue, "0123456789")]) {
        unsigned long long n = strtoull(queue, NULL, 10);
        if (n <= INT32_MAX) queue_limit = n;  /* zero: unlimited, as before */
    }
    const char *setting = getenv("PLAIN_WORKERS");
    char *end;
    long limit = setting ? strtol(setting, &end, 10) : 4;
    if (limit < 1 || limit > 64 || (setting && *end)) limit = 4;
    /* One thread shows that there are threads; the others start when there is work for them. */
    pthread_t thread;
    pthread_mutex_lock(&pool_mu);
    timed_cond(&pool_done);
    if (pthread_create(&thread, NULL, pool_worker, NULL) == 0) {
        pthread_detach(thread);
        pool_threads = pool_idle = 1;
        pool_size = (int)limit;
    }
    pthread_mutex_unlock(&pool_mu);
    if (pool_size) atexit(pool_stop);
}

void *pl_job_start(JobFn fn, void *env) {
    BgJob *j = GC_MALLOC(sizeof *j);
    j->fn = fn;
    j->env = env;
    j->line = pl_line;
    j->file = pl_file;
    j->seed = rng_state ^ 0xD1B54A32D192ED03ULL;
    const char *trace = pl_trace_context();
    if (*trace) memcpy(j->traceparent, trace, sizeof j->traceparent);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    int pooled = 1;
#else
    int pooled = !pl_debug_depth;
#endif
    /* An item of parallel work is in no job of the pool, so it does its own background work. */
    if (pooled && (!in_background || working_on)) {
        pthread_once(&pool_once, pool_start);
        pthread_mutex_lock(&pool_mu);
        int full = queue_limit && queue_waiting >= queue_limit;
        if (pool_size && !pool_stopping && !(full && in_background)) {
            if (full) {
                queue_rejected++;
                pthread_mutex_unlock(&pool_mu);
                /* A caught failure may immediately try another submission. */
                pl_fail_kind("overload", "The background queue is full.");
            }
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            j->debug_id = pl_dbg_create(j->file, j->line);
#endif
            if (working_on) {
                j->parent = working_on;
                j->older = working_on->children;
                if (j->older) j->older->younger = j;
                working_on->children = j;
            }
            queue_waiting++;
            j->queued = 1;
            j->prev = pool_tail;
            if (pool_tail) pool_tail->next = j;
            else pool_head = j;
            pool_tail = j;
            pool_next();
            pthread_mutex_unlock(&pool_mu);
            return j;
        }
        pthread_mutex_unlock(&pool_mu);
    }
    /* No threads, no room in the queue for work of the work, or a debugger that goes sentence by sentence. */
    if (working_on) do_job(j);
    else {
        if (pl_debug_depth) run_job(j);
        else worker_inline(job_worker, j);
        j->env = NULL;
        j->done = 1;  /* not shared until this function returns */
    }
    return j;
}

static int64_t *copy_record(int64_t *payload);

/* ms: how long at most, or less than nothing for as long as it takes */
static int64_t job_result(BgJob *j, const char *what, double ms) {
    if (!j) pl_fail_kind("function", "\"%s\" holds no background work yet.", what);
    pthread_mutex_lock(&pool_mu);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    int tracked = !j->done && j->debug_id;
    if (tracked) pl_dbg_wait(j->debug_id, 1);
#endif
    if (!j->done) {
        BgJob *self = working_on;
        /* A job that asks for one nobody has started does it itself, unless a worker is free to take every job
         * in the queue. So a job only ever waits for jobs that have started, and they can't wait for each other. */
        if (self && ms < 0 && j->queued && !pool_stopping &&
            (queue_waiting > (unsigned long long)pool_idle ||
             (unsigned long long)(pool_running + pool_returning) + queue_waiting > (unsigned long long)pool_size)) {
            pool_unlink(j);
            pthread_mutex_unlock(&pool_mu);
            do_job(j);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
            pl_dbg_inline(j->debug_id, j->failed);
#endif
            pthread_mutex_lock(&pool_mu);
        } else {
            struct timespec until = {0};
            if (ms >= 0) until = time_after(ms);
            if (self) {
                self->waiting = 1;
                pool_leave();
            }
            while (!j->done && !(self && cancelled_work()) && !(ms >= 0 && time_reached(until))) {
                if (ms >= 0) pthread_cond_timedwait(&pool_done, &pool_mu, &until);
                else pthread_cond_wait(&pool_done, &pool_mu);
            }
            if (self) {
                self->waiting = 0;
                if (cancelled_work()) {
                    pool_running++;   /* only to leave */
                    pthread_mutex_unlock(&pool_mu);
                    leave_cancelled();
                }
                pool_return();
            }
        }
    }
    int done = j->done;
    pthread_mutex_unlock(&pool_mu);
#ifdef PLAIN_PRIVATE_PARALLEL_DEBUG
    if (tracked) pl_dbg_wait(j->debug_id, 0);
#endif
    if (!done) pl_fail_kind("timeout", "The background work took longer than %.15g seconds.", ms / 1000);
    if (j->cancelled) pl_fail_kind("cancelled", "The background work was cancelled.");
    if (j->failed) {
        pl_line = j->err_line;
        pl_file = j->err_file;
        /* A job can be waited on repeatedly. Never expose its stored record. */
        propagate(copy_record(j->err_payload), j->err_kind, "%s", j->err);
    }
    return j->value;
}

int64_t pl_job_wait(void *job, const char *what) { return job_result(job, what, -1); }

/* "wait for job, waiting at most 5 seconds" */
int64_t pl_job_wait_most(void *job, const char *what, double ms) { return job_result(job, what, ms < 0 ? 0 : ms); }

/* A copy of a value that shares nothing that can change: lists, tables, things and texts are copied all
 * the way down (a thing met again is the same copy again, so rings of things stay rings). */
typedef struct {
    int64_t *from, *to;
    int64_t n, cap;
    int containers;  /* explicit copies preserve shared containers; background capture is unchanged */
} Seen;

static void remember_copy(Seen *seen, int64_t v, void *c) {
    if (seen->n == seen->cap) {
        seen->cap = seen->cap ? seen->cap * 2 : 16;
        int64_t *f = GC_MALLOC(seen->cap * sizeof(int64_t)), *t = GC_MALLOC(seen->cap * sizeof(int64_t));
        if (seen->n) memcpy(f, seen->from, seen->n * sizeof(int64_t)), memcpy(t, seen->to, seen->n * sizeof(int64_t));
        seen->from = f, seen->to = t;
    }
    seen->from[seen->n] = v;
    seen->to[seen->n++] = (int64_t)(intptr_t)c;
}

static int64_t deep(int64_t v, const char *d, Seen *seen) {
    if (seen->containers && v && (*d == 'L' || *d == 'M'))
        for (int64_t i = 0; i < seen->n; i++)
            if (seen->from[i] == v) return seen->to[i];
    switch (*d) {
    case '?': return !v || pl_desc_boxed(d + 1) ? v : deep(v, d + 1, seen);   /* a box never changes */
    case 's': return (int64_t)(intptr_t)pl_strdup((const char *)(intptr_t)v);
    case 'L': {
        List *l = (List *)(intptr_t)v, *c = pl_list_of(d + 1);
        if (seen->containers && v) remember_copy(seen, v, c);
        for (int64_t i = 0; l && i < l->len; i++) pl_list_add(c, deep(l->items[i], d + 1, seen));
        return (int64_t)(intptr_t)c;
    }
    case 'M': {
        Map *m = (Map *)(intptr_t)v;
        Map *c = pl_map_new(d[1] == 's');
        if (seen->containers && v) remember_copy(seen, v, c);
        const char *vd = pl_skip_desc(d + 1);
        List *keys = pl_map_keys(m);
        for (int64_t i = 0; i < keys->len; i++) {
            int64_t k = keys->items[i];
            pl_map_set(c, d[1] == 's' ? deep(k, "s", seen) : k, deep(pl_map_value_at(m, k), vd, seen));
        }
        return (int64_t)(intptr_t)c;
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        if (!o) return 0;
        for (int64_t i = 0; i < seen->n; i++)
            if (seen->from[i] == v) return seen->to[i];
        const Kind *k = &kinds[o[0]];
        int64_t *c = pl_alloc((k->nfields + 1) * sizeof(int64_t));
        c[0] = o[0];
        remember_copy(seen, v, c);
        for (int i = 0; i < k->nfields; i++) c[i + 1] = deep(o[i + 1], k->descs[i], seen);
        return (int64_t)(intptr_t)c;
    }
    default: return v;   /* numbers, yes/no, money, functions: nothing in them can change */
    }
}

int64_t pl_graph_copy(int64_t v, const char *desc) {
    Seen seen = {.containers = 1};
    return deep(v, desc, &seen);
}

int64_t pl_deep_copy(int64_t v, const char *desc) {
    Seen seen = {0};
    return deep(v, desc, &seen);
}

static int64_t *copy_record(int64_t *payload) {
    return (int64_t *)(intptr_t)pl_graph_copy((int64_t)(intptr_t)payload, "K");
}

/* Snapshot before a rollback can change the original object. */
int64_t pl_raise_record(const char *message, int64_t *payload) {
    if (!payload) pl_fail_kind("nothing", "An error payload cannot be nothing.");
    int64_t *copy = copy_record(payload);
    propagate(copy, kinds[copy[0]].name, "%s", nz(message));
    return 0;
}

/* "do the following as one change": before it, what every list, table and thing reachable from the names it can
 * change holds is kept; if it fails, each one gets back what it held, in place, so every name holding the same
 * one sees it as it was. */
typedef struct {
    char kind;          /* 'L' list, 'M' table, 'K' thing */
    void *obj;
    int64_t len;
    void *old;
} Kept;

typedef struct {
    Kept *items;
    int64_t n, cap;
    int64_t *seen;      /* lists, tables and things already kept: a hash table of their addresses */
    int64_t nseen, slots;
} Snap;

void *pl_map_save(Map *m);
void pl_map_restore(Map *m, void *saved);

void *pl_snap_new(void) { return pl_alloc(sizeof(Snap)); }

static int64_t snap_slot(const Snap *s, int64_t v) {
    uint64_t at = ((uint64_t)v >> 4) * 0x9E3779B97F4A7C15u;
    for (int64_t i = (int64_t)(at >> 32) & (s->slots - 1);; i = (i + 1) & (s->slots - 1))
        if (!s->seen[i] || s->seen[i] == v) return i;
}

static int snap_seen(Snap *s, int64_t v) {
    if (s->nseen * 2 >= s->slots) {
        Snap wider = {.slots = s->slots ? s->slots * 2 : 64};
        wider.seen = GC_MALLOC(wider.slots * sizeof(int64_t));
        for (int64_t i = 0; i < s->slots; i++)
            if (s->seen[i]) wider.seen[snap_slot(&wider, s->seen[i])] = s->seen[i];
        s->seen = wider.seen;
        s->slots = wider.slots;
    }
    int64_t i = snap_slot(s, v);
    if (s->seen[i]) return 1;
    s->seen[i] = v;
    s->nseen++;
    return 0;
}

static void snap_keep(Snap *s, char kind, void *obj, int64_t len, void *old) {
    if (s->n == s->cap) {
        s->cap = s->cap ? s->cap * 2 : 16;
        Kept *k = GC_MALLOC(s->cap * sizeof *k);
        if (s->n) memcpy(k, s->items, s->n * sizeof *k);
        s->items = k;
    }
    s->items[s->n++] = (Kept){kind, obj, len, old};
}

void pl_snap_add(void *snap, int64_t v, const char *d) {
    Snap *s = snap;
    switch (*d) {
    case '?':
        if (v && !pl_desc_boxed(d + 1)) pl_snap_add(snap, v, d + 1);
        return;
    case 'L': {
        List *l = (List *)(intptr_t)v;
        if (!l || snap_seen(s, v)) return;
        int64_t *old = l->len ? (l->plain ? GC_MALLOC_ATOMIC(l->len * sizeof(int64_t)) : GC_MALLOC(l->len * sizeof(int64_t))) : NULL;
        if (l->len) memcpy(old, l->items, l->len * sizeof(int64_t));
        snap_keep(s, 'L', l, l->len, old);
        for (int64_t i = 0; i < l->len; i++) pl_snap_add(snap, l->items[i], d + 1);
        return;
    }
    case 'M': {
        Map *m = (Map *)(intptr_t)v;
        if (!m || snap_seen(s, v)) return;
        snap_keep(s, 'M', m, 0, pl_map_save(m));
        const char *vd = pl_skip_desc(d + 1);
        List *keys = pl_map_keys(m);
        for (int64_t i = 0; i < keys->len; i++) pl_snap_add(snap, pl_map_value_at(m, keys->items[i]), vd);
        return;
    }
    case 'K': {
        int64_t *o = (int64_t *)(intptr_t)v;
        if (!o || snap_seen(s, v)) return;
        const Kind *k = &kinds[o[0]];
        int64_t *old = GC_MALLOC((k->nfields + 1) * sizeof(int64_t));
        memcpy(old, o, (k->nfields + 1) * sizeof(int64_t));
        snap_keep(s, 'K', o, k->nfields + 1, old);
        for (int i = 0; i < k->nfields; i++) pl_snap_add(snap, o[i + 1], k->descs[i]);
        return;
    }
    default: return;   /* numbers, texts, money, functions: nothing in them can change */
    }
}

void pl_snap_restore(void *snap) {
    Snap *s = snap;
    for (int64_t i = 0; i < s->n; i++) {
        Kept *k = &s->items[i];
        if (k->kind == 'L') {
            List *l = k->obj;
            l->len = l->cap = k->len;
            l->items = k->old;
        } else if (k->kind == 'M') pl_map_restore(k->obj, k->old);
        else memcpy(k->obj, k->old, k->len * sizeof(int64_t));
    }
}

/* ── money: whole cents in a slot; money that still has to be rounded is an exact fraction of cents ── */

typedef struct {
    int64_t n, d;
} Exact;

static int64_t whole_money(__int128 value) {
    if (value < INT64_MIN || value > INT64_MAX)
        pl_fail_kind("money", "This amount of money is too large.");
    return (int64_t)value;
}

int64_t pl_money_op(int64_t a, int64_t b, int32_t op) {
    return whole_money(op == 0 ? (__int128)a + b : op == 1 ? (__int128)a - b : (__int128)a * b);
}

int64_t pl_money_sum(List *l) {
    /* At most INT64_MAX signed 64-bit terms fit in a signed 128-bit accumulator. */
    __int128 total = 0;
    for (int64_t i = 0; i < l->len; i++) total += l->items[i];
    return whole_money(total);
}

static Exact exact_make(__int128 n, __int128 d) {
    if (d == 0) pl_fail_kind("math", "Division by zero.");
    if (d < 0) n = -n, d = -d;
    __int128 a = n < 0 ? -n : n, b = d;
    while (b) {
        __int128 t = a % b;
        a = b;
        b = t;
    }
    if (a > 1) n /= a, d /= a;
    if (n >= ((__int128)1 << 63) || -n >= ((__int128)1 << 63) || d >= ((__int128)1 << 63))
        pl_fail_kind("money", "This amount of money is too large.");
    Exact e = {(int64_t)n, (int64_t)d};
    return e;
}

Exact pl_exact_add(int64_t n1, int64_t d1, int64_t n2, int64_t d2) {
    return exact_make((__int128)n1 * d2 + (__int128)n2 * d1, (__int128)d1 * d2);
}

Exact pl_exact_mul(int64_t n1, int64_t d1, int64_t n2, int64_t d2) {
    return exact_make((__int128)n1 * n2, (__int128)d1 * d2);
}

/* a decimal number as an exact fraction, to nine places */
Exact pl_float_ratio(double x) { return exact_make(llround(x * 1e9), 1000000000); }

/* mode 0: to the nearest cent, halves away from zero; 1: up; 2: down */
int64_t pl_exact_round(int64_t n, int64_t d, int32_t mode) {
    int64_t q = n / d, r = n % d;
    if (r == 0) return q;
    if (mode == 1) return n > 0 ? q + 1 : q;
    if (mode == 2) return n < 0 ? q - 1 : q;
    __int128 twice = (__int128)(r < 0 ? -r : r) * 2;
    return twice >= d ? (n < 0 ? q - 1 : q + 1) : q;
}

Exact pl_money_average(List *l) {
    if (!l || l->len == 0) pl_fail_kind("list", "There is no average of an empty list.");
    __int128 s = 0;
    for (int64_t i = 0; i < l->len; i++) s += l->items[i];
    return exact_make(s, l->len);
}

/* What programs call: the result is written where they say. A pair returned by value travels differently on
   Linux (two registers) and Windows (memory the caller gives), so programs never take one back. */
void pl_exact_add_to(Exact *out, int64_t n1, int64_t d1, int64_t n2, int64_t d2) { *out = pl_exact_add(n1, d1, n2, d2); }
void pl_exact_mul_to(Exact *out, int64_t n1, int64_t d1, int64_t n2, int64_t d2) { *out = pl_exact_mul(n1, d1, n2, d2); }
void pl_float_ratio_to(Exact *out, double x) { *out = pl_float_ratio(x); }
void pl_money_average_to(Exact *out, List *l) { *out = pl_money_average(l); }

/* ── exact numbers: "0.1 exactly" is the fraction 1/10, kept as a whole numerator and denominator ── */

static Ratio *ratio_make(__int128 n, __int128 d) {
    if (d == 0) pl_fail_kind("math", "Division by zero.");
    if (d < 0) n = -n, d = -d;
    __int128 a = n < 0 ? -n : n, b = d;
    while (b) {
        __int128 t = a % b;
        a = b;
        b = t;
    }
    if (a > 1) n /= a, d /= a;
    if (n >= ((__int128)1 << 63) || -n >= ((__int128)1 << 63) || d >= ((__int128)1 << 63))
        pl_fail_kind("math", "This exact number is too large.");
    Ratio *r = GC_MALLOC_ATOMIC(sizeof *r);
    r->n = (int64_t)n;
    r->d = (int64_t)d;
    return r;
}

Ratio *pl_ratio_from_int(int64_t v) { return ratio_make(v, 1); }

/* "  -12.345 " exactly; anything else is not a number */
Ratio *pl_ratio_from_text(const char *s) {
    const char *t = nz(s);
    while (is_space(*t)) t++;
    int neg = *t == '-';
    if (*t == '-' || *t == '+') t++;
    __int128 n = 0, d = 1;
    int digits = 0, point = 0;
    for (; *t; t++) {
        if (*t >= '0' && *t <= '9') {
            if (n > ((__int128)1 << 100)) pl_fail_kind("math", "This exact number is too large.");
            n = n * 10 + (*t - '0');
            if (point) d *= 10;
            digits++;
        } else if (*t == '.' && !point) {
            point = 1;
        } else {
            break;
        }
    }
    while (is_space(*t)) t++;
    if (!digits || *t) pl_fail_kind("number", "\"%s\" is not a number.", nz(s));
    return ratio_make(neg ? -n : n, d);
}

Ratio *pl_ratio_op(Ratio *a, Ratio *b, int32_t op) {
    switch (op) {
    case 0: return ratio_make((__int128)a->n * b->d + (__int128)b->n * a->d, (__int128)a->d * b->d);
    case 1: return ratio_make((__int128)a->n * b->d - (__int128)b->n * a->d, (__int128)a->d * b->d);
    case 2: return ratio_make((__int128)a->n * b->n, (__int128)a->d * b->d);
    default: return ratio_make((__int128)a->n * b->d, (__int128)a->d * b->n);
    }
}

Ratio *pl_ratio_new(int64_t n, int64_t d) { return ratio_make(n, d); }

void pl_ratio_too_large(void) { pl_fail_kind("math", "This exact number is too large."); }

Ratio *pl_ratio_pow(Ratio *a, int64_t e) {
    if (a->d == 1 && (a->n == 1 || a->n == -1)) return pl_ratio_from_int(a->n == -1 && e % 2 != 0 ? -1 : 1);
    Ratio *r = pl_ratio_from_int(1);
    Ratio *base = e < 0 ? ratio_make(a->d, a->n) : a;
    for (int64_t k = e < 0 ? -e : e; k > 0; k--) r = pl_ratio_op(r, base, 2);
    return r;
}

int32_t pl_ratio_cmp(Ratio *a, Ratio *b) {
    __int128 x = (__int128)a->n * b->d, y = (__int128)b->n * a->d;
    return (x > y) - (x < y);
}

Ratio *pl_ratio_abs(Ratio *a) { return a->n < 0 ? ratio_make(-(__int128)a->n, a->d) : a; }

/* rounded: half away from zero; up and down: towards bigger and smaller */
int64_t pl_ratio_round(Ratio *a, int32_t mode) { return pl_exact_round(a->n, a->d, mode); }

int64_t pl_ratio_to_int(Ratio *a) { return a->n / a->d; }

double pl_ratio_to_float(Ratio *a) { return (double)a->n / (double)a->d; }

Ratio *pl_ratio_sum(List *l) {
    Ratio *s = pl_ratio_from_int(0);
    for (int64_t i = 0; l && i < l->len; i++) s = pl_ratio_op(s, (Ratio *)(intptr_t)l->items[i], 0);
    return s;
}

Ratio *pl_ratio_average(List *l) {
    if (!l || l->len == 0) pl_fail_kind("list", "There is no average of an empty list.");
    return pl_ratio_op(pl_ratio_sum(l), pl_ratio_from_int(l->len), 3);
}

/* 1/4 is 0.25 and 3 is 3: written in full when it has an end; otherwise as a fraction, 1/3 */
void pl_ratio_text(Buf *b, Ratio *a) {
    char tmp[96];
    int64_t d = a->d;
    while (d % 2 == 0) d /= 2;
    while (d % 5 == 0) d /= 5;
    if (d != 1) {
        snprintf(tmp, sizeof tmp, "%lld/%lld", (long long)a->n, (long long)a->d);
        buf_puts(b, tmp);
        return;
    }
    uint64_t magnitude = (uint64_t)a->n;
    if (a->n < 0) {
        buf_putc(b, '-');
        magnitude = 0 - magnitude;
    }
    uint64_t divisor = (uint64_t)a->d;
    snprintf(tmp, sizeof tmp, "%llu", (unsigned long long)(magnitude / divisor));
    buf_puts(b, tmp);
    uint64_t remainder = magnitude % divisor;
    if (remainder != 0) buf_putc(b, '.');
    // Generate one digit at a time so long terminating decimals need no large power of ten.
    while (remainder != 0) {
        unsigned __int128 scaled = (unsigned __int128)remainder * 10;
        buf_putc(b, (char)('0' + scaled / divisor));
        remainder = (uint64_t)(scaled % divisor);
    }
}

/* "x with 2 decimals", rounded half away from zero */
char *pl_ratio_decimals(Ratio *a, int64_t places) {
    if (places < 0) places = 0;
    if (places > 18) places = 18;
    __int128 scale = 1;
    for (int64_t i = 0; i < places; i++) scale *= 10;
    __int128 n = (__int128)a->n * scale, q = n / a->d, r = n % a->d;
    if (r != 0 && (r < 0 ? -r : r) * 2 >= a->d) q += n < 0 ? -1 : 1;
    int neg = q < 0;
    unsigned __int128 u = neg ? -q : q;
    char digits[64];
    int k = 0;
    do {
        digits[k++] = (char)('0' + (int)(u % 10));
        u /= 10;
    } while (u);
    while (k <= places) digits[k++] = '0';
    Buf b = {0};
    if (neg) buf_putc(&b, '-');
    for (int i = k - 1; i >= 0; i--) {
        buf_putc(&b, digits[i]);
        if (i == places && places > 0) buf_putc(&b, '.');
    }
    return buf_take(&b);
}

/* "C2dollars." -> places after the point and the currency's name */
static const char *money_desc(const char *d, int *digits, char *name, size_t size) {
    *digits = d[1] - '0';
    const char *end = strchr(d, '.');
    size_t n = (size_t)(end - d - 2);
    if (n >= size) n = size - 1;
    memcpy(name, d + 2, n);
    name[n] = 0;
    return end + 1;
}

void pl_money_text(Buf *b, int64_t v, const char *d) {
    int digits;
    char name[64], tmp[96];
    money_desc(d, &digits, name, sizeof name);
    unsigned long long a = v < 0 ? 0ULL - (unsigned long long)v : (unsigned long long)v, p = 1;
    for (int i = 0; i < digits; i++) p *= 10;
    if (digits == 0) snprintf(tmp, sizeof tmp, "%s%llu %s", v < 0 ? "-" : "", a, name);
    else snprintf(tmp, sizeof tmp, "%s%llu.%0*llu %s", v < 0 ? "-" : "", a / p, digits, a % p, name);
    buf_puts(b, tmp);
}

double pl_money_scale(const char *d) {
    double p = 1;
    for (int i = 0; i < d[1] - '0'; i++) p *= 10;
    return p;
}

/* ── text for web pages: "x as html", "page filled with values" ── */

char *pl_html(const char *s) {
    Buf b = {0};
    buf_puts(&b, "");
    for (; *s; s++) {
        switch (*s) {
        case '&': buf_puts(&b, "&amp;"); break;
        case '<': buf_puts(&b, "&lt;"); break;
        case '>': buf_puts(&b, "&gt;"); break;
        case '"': buf_puts(&b, "&quot;"); break;
        case '\'': buf_puts(&b, "&#39;"); break;
        default: buf_putc(&b, *s);
        }
    }
    return buf_take(&b);
}

/* {{name}} in the text becomes the value of name from the table, made safe for HTML */
char *pl_fill(const char *text, Map *m, const char *value_desc) {
    Buf b = {0};
    buf_puts(&b, "");
    const char *s = nz(text);
    for (;;) {
        const char *a = strstr(s, "{{"), *e = a ? strstr(a + 2, "}}") : NULL;
        if (!a || !e) {
            buf_puts(&b, s);
            return buf_take(&b);
        }
        char *name = pl_alloc_text((size_t)(e - a - 2) + 1);
        memcpy(name, a + 2, (size_t)(e - a - 2));
        name[e - a - 2] = 0;
        int64_t key = (int64_t)(intptr_t)name;
        if (pl_map_has(m, key)) {
            buf_put(&b, s, (size_t)(a - s));
            buf_puts(&b, pl_html(pl_to_text(pl_map_value_at(m, key), value_desc)));
        } else buf_put(&b, s, (size_t)(e + 2 - s));
        s = e + 2;
    }
}


#if defined(__linux__) && !defined(__wasi__)
#include <sys/resource.h>

/* Only explicitly profiled native add statements call these hooks. The weak
 * slots have fixed addresses, are never scanned, and are never explicitly freed. */
enum { PROFILE_SITES = 256, PROFILE_SAMPLES = 8192 };
typedef struct {
    const char *file;
    int line;
    uint64_t requested, surviving, missed;
} GrowthSite;
typedef struct {
    void *weak;
    size_t bytes;
    int site;
} GrowthSample;
typedef struct {
    GrowthSite sites[PROFILE_SITES];
    GrowthSample samples[PROFILE_SAMPLES];
    int nsites, nsamples;
    uint64_t overflow;
} GrowthProfile;

static GrowthProfile *growth;
static int snapshot_done;

static GrowthProfile *profile_data(void) {
    if (!growth) {
        growth = GC_MALLOC_ATOMIC_UNCOLLECTABLE(sizeof *growth);
        if (!growth) abort();
        memset(growth, 0, sizeof *growth);
    }
    return growth;
}

void pl_profile_add(List *l, int64_t value, const char *file, int line) {
    int64_t old = l->cap;
    pl_list_add(l, value);
    if (old == l->cap || !pthread_equal(pthread_self(), profile_main) || snapshot_done) return;
    GrowthProfile *p = profile_data();
    size_t size = l->cap * sizeof *l->items;
    int i = 0;
    while (i < p->nsites && (p->sites[i].line != line || strcmp(p->sites[i].file, file))) i++;
    if (i == PROFILE_SITES) {
        p->overflow += size;
        return;
    }
    if (i == p->nsites) {
        p->sites[i].file = file;
        p->sites[i].line = line;
        p->nsites++;
    }
    GrowthSite *site = &p->sites[i];
    site->requested += size;
    if (p->nsamples < PROFILE_SAMPLES) {
        GrowthSample *s = &p->samples[p->nsamples];
        s->weak = l->items;
        s->bytes = size;
        s->site = i;
        if (GC_general_register_disappearing_link(&s->weak, l->items) == GC_SUCCESS) {
            p->nsamples++;
            return;
        }
        s->weak = NULL;
    }
    site->missed += size;
}

static void *profile_count(void *arg) {
    GrowthProfile *p = arg;
    for (int i = 0; i < p->nsamples; ++i) {
        GrowthSample *s = &p->samples[i];
        if (s->weak) p->sites[s->site].surviving += s->bytes;
    }
    return NULL;
}

void pl_profile_snapshot(int line) {
    if (!pthread_equal(pthread_self(), profile_main) || snapshot_done) return;
    snapshot_done = 1;
    GrowthProfile *p = profile_data();
    GC_gcollect();
    GC_call_with_alloc_lock(profile_count, p);
    struct rusage usage;
    long peak = getrusage(RUSAGE_SELF, &usage) == 0 ? usage.ru_maxrss : -1;
    fprintf(stderr, "plain-list-profile before_line=%d peak_rss_kib=%ld overflow_bytes=%llu\n",
            line, peak, (unsigned long long)p->overflow);
    for (int i = 0; i < p->nsites; ++i) {
        GrowthSite *site = &p->sites[i];
        fprintf(stderr, "plain-list-growth line=%d requested_bytes=%llu sampled_surviving_bytes=%llu unsampled_bytes=%llu file=",
                site->line, (unsigned long long)site->requested, (unsigned long long)site->surviving,
                (unsigned long long)site->missed);
        for (const unsigned char *b = (const unsigned char *)site->file; *b; b++) {
            if (*b <= 32 || *b == 127 || *b == '%') fprintf(stderr, "%%%02X", *b);
            else fputc(*b, stderr);
        }
        fputc('\n', stderr);
    }
}
#endif
