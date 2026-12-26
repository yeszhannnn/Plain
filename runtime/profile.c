/* plain profile: where a program's processor time goes. Linked only by that command.
 *
 * Each function keeps on its stack a frame that names the sentence it is doing, and pl_frame leads to the frame of
 * the function a thread is in. While the program computes, a timer interrupts the thread that does, and the handler
 * walks that thread's own frames. A program that waits is never interrupted. */
#define _GNU_SOURCE
#include <errno.h>
#include <signal.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/time.h>
#include <time.h>
#include <unistd.h>

typedef struct { const char *name; uint64_t self, all, seen; } Function;    /* the compiler writes these two */
typedef struct { const char *file; int32_t line, function; uint64_t self, all, seen; } Sentence;
typedef struct Frame { struct Frame *volatile caller; Sentence *volatile at; } Frame;

extern _Thread_local void *volatile pl_frame;
extern Sentence pl_sentences[];
extern const int32_t pl_sentence_count;
extern Function pl_functions[];
extern const int32_t pl_function_count;

enum { SHOWN = 15 };
static atomic_flag busy = ATOMIC_FLAG_INIT;
static uint64_t samples, outside;

static void tick(int sig) {
    (void)sig;
    int saved = errno;
    while (atomic_flag_test_and_set_explicit(&busy, memory_order_acquire)) {}   /* another thread's handler */
    samples++;
    int here = 1;
    for (Frame *f = pl_frame; f; f = f->caller) {
        Sentence *s = f->at;
        if (!s) continue;
        Function *fn = &pl_functions[s->function];
        if (here) s->self++, fn->self++, here = 0;
        if (s->seen != samples) s->seen = samples, s->all++;                    /* once, however deep it calls itself */
        if (fn->seen != samples) fn->seen = samples, fn->all++;
    }
    outside += here;
    atomic_flag_clear_explicit(&busy, memory_order_release);
    errno = saved;
}

/* The report goes out by write: it is also made when Ctrl+C stops the program. */
static char out[32768];
static size_t used;
static void put(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(out + used, sizeof out - used, fmt, ap);
    va_end(ap);
    if (n > 0) used += (size_t)n < sizeof out - used ? (size_t)n : sizeof out - used - 1;
}

/* A name on one line, whatever is in it. */
static void put_name(const char *s) {
    char name[200];
    size_t n = 0;
    while (n < sizeof name - 1 && s[n]) name[n] = s[n], n++;
    if (s[n]) while (n && ((unsigned char)s[n] & 0xc0) == 0x80) n--;           /* not through the middle of a letter */
    name[n] = 0;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = (unsigned char)name[i], next = i + 1 < n ? (unsigned char)name[i + 1] : 0;
        if (c < 32 || c == 127) put("?");
        else if (c == 0xc2 && next == 0x85) put("?"), i++;
        else if (c == 0xe2 && next == 0x80 && i + 2 < n && ((unsigned char)name[i + 2] & 0xfe) == 0xa8) put("?"), i += 2;
        else put("%c", c);
    }
}

static double share(uint64_t n) { return 100.0 * (double)n / (double)samples; }

static void report(void) {
    static atomic_flag done = ATOMIC_FLAG_INIT;
    if (atomic_flag_test_and_set(&done)) return;
    struct itimerval off = {{0, 0}, {0, 0}};
    setitimer(ITIMER_PROF, &off, NULL);
    signal(SIGPROF, SIG_IGN);
    struct rusage u = {0};
    getrusage(RUSAGE_SELF, &u);
    double seconds = (double)(u.ru_utime.tv_sec + u.ru_stime.tv_sec) + (double)(u.ru_utime.tv_usec + u.ru_stime.tv_usec) / 1e6;
#ifdef __APPLE__
    double memory = (double)u.ru_maxrss / 1048576.0;
#else
    double memory = (double)u.ru_maxrss / 1024.0;
#endif
    put("Profile: %.3f s of processor time, %.0f MB of memory at most.\n", seconds, memory);
    if (samples < 5) {
        put("That is too little to say where it went: give the program more to do.\n");
    } else {
        put("   self  with calls  sentence\n");
        for (int row = 0; row < SHOWN; row++) {
            Sentence *best = NULL;
            for (int i = 0; i < pl_sentence_count; i++) {
                Sentence *s = &pl_sentences[i];
                if (s->self && (!best || s->self > best->self)) best = s;
            }
            if (!best) break;
            put("%6.1f%%  %9.1f%%  ", share(best->self), share(best->all));
            char here[4096];
            size_t n = getcwd(here, sizeof here) ? strlen(here) : 0;
            put_name(n && !strncmp(best->file, here, n) && best->file[n] == '/' ? best->file + n + 1 : best->file);
            put(":%d\n", best->line);
            best->self = 0;
        }
        if (outside) put("%6.1f%%              the runtime itself (memory, network, other threads)\n", share(outside));
        if (pl_function_count > 1) {
            put("   self  with calls  function\n");
            for (int row = 0; row < SHOWN; row++) {
                Function *best = NULL;
                for (int i = 0; i < pl_function_count; i++) {
                    Function *f = &pl_functions[i];
                    if (f->all && (!best || f->all > best->all || (f->all == best->all && f->self > best->self))) best = f;
                }
                if (!best) break;
                put("%6.1f%%  %9.1f%%  ", share(best->self), share(best->all));
                put_name(best->name);
                put("\n");
                best->all = 0;
            }
        }
    }
    for (size_t at = 0; at < used;) {
        ssize_t n = write(2, out + at, used - at);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) break;
        at += (size_t)n;
    }
}

static void leave(void) {
    fflush(stdout);                 /* what the program said comes first */
    report();
}

static void stop(int sig) {
    report();
    signal(sig, SIG_DFL);
    raise(sig);
}

void pl_profile_start(void) {
    struct sigaction a;
    memset(&a, 0, sizeof a);
    sigfillset(&a.sa_mask);
    a.sa_flags = SA_RESTART;
    a.sa_handler = tick;
    struct itimerval each = {{0, 1000}, {0, 1000}};
    if (atexit(leave) || sigaction(SIGPROF, &a, NULL) || setitimer(ITIMER_PROF, &each, NULL))
        fputs("The profile isn't available: I couldn't start the timer.\n", stderr);
    a.sa_flags = 0;                 /* a site has its own handlers for these two, and leaves in the ordinary way */
    a.sa_handler = stop;
    sigaction(SIGINT, &a, NULL);
    sigaction(SIGTERM, &a, NULL);
}
