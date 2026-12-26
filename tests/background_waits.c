/* PLAIN_WORKERS bounds the background work that works; work that waits gives its place away. */
#include "../runtime/core.c"
#include <assert.h>

static int64_t add_one(void *p) { return *(int *)p + 1; }

static int64_t short_wait(void *p) {
    pl_wait(*(int *)p % 7);
    return *(int *)p;
}

static int64_t long_wait(void *p) {
    (void)p;
    pl_wait(60000);
    return 1;
}

static int64_t waits_for_long(void *p) {
    void *inner = pl_job_start(long_wait, p);
    return pl_job_wait(inner, "inner");
}

/* Each level waits for two more: with one place, nothing but giving it away lets this end. */
static int64_t tree(void *p) {
    int depth = *(int *)p;
    if (!depth) return 1;
    int *next = GC_MALLOC(sizeof *next);
    *next = depth - 1;
    void *left = pl_job_start(tree, next), *right = pl_job_start(tree, next);
    if (depth % 3 == 0) pl_wait(1);
    return pl_job_wait(left, "left") + pl_job_wait(right, "right");
}

static int is_cancelled(BgJob *job) {
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_wait(job, "job");
        pl_try_pop();
        return 0;
    }
    assert(!strcmp(error_kind, "cancelled"));
    return 1;
}

static void until_waiting(BgJob *job) {
    for (int waits = 0; !waits;) {
        pthread_mutex_lock(&pool_mu);
        BgJob *last = job;
        while (last->inner) last = last->inner;
        waits = last->waiting;
        pthread_mutex_unlock(&pool_mu);
        if (!waits) nanosleep(&(struct timespec){0, 100000}, NULL);
    }
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    int seven = 7;

    /* A hundred long waits leave the only place free. */
    BgJob *waiting[100];
    for (int i = 0; i < 100; i++) waiting[i] = pl_job_start(long_wait, NULL);
    assert(pl_job_wait(pl_job_start(add_one, &seven), "work") == 8);
    until_waiting(waiting[99]);
    for (int i = 0; i < 100; i++) pl_job_cancel(waiting[i], "waiting");
    for (int i = 0; i < 100; i++) assert(is_cancelled(waiting[i]) && is_cancelled(waiting[i]));

    /* A time limit ends the waiting, not the work. */
    int slow = 6;
    BgJob *late = pl_job_start(long_wait, NULL);
    if (setjmp(*(jmp_buf *)pl_try_push()) == 0) {
        pl_job_wait_most(late, "late", 20);
        assert(0);
    }
    assert(!strcmp(error_kind, "timeout") && !late->done);
    pl_job_cancel(late, "late");
    assert(is_cancelled(late));
    assert(pl_job_wait_most(pl_job_start(short_wait, &slow), "slow", 10000) == 6);

    /* Work a cancelled job started stops with it. */
    for (int round = 0; round < 100; round++) {
        BgJob *outer = pl_job_start(waits_for_long, NULL);
        if (round % 2) until_waiting(outer);
        for (;;) {   /* it may be working just now: then the request does nothing */
            pl_job_cancel(outer, "outer");
            pthread_mutex_lock(&pool_mu);
            int done = outer->done;
            pthread_mutex_unlock(&pool_mu);
            if (done) break;
        }
        assert(is_cancelled(outer));
    }

    for (int round = 0; round < 5; round++) {
        int depth = 11;
        assert(pl_job_wait(pl_job_start(tree, &depth), "tree") == 2048);
    }

    /* Cancelling races with ending: each job has one of the two results, for good. */
    enum { MANY = 1000 };
    static BgJob *many[MANY];
    static int number[MANY];
    for (int i = 0; i < MANY; i++) {
        number[i] = i;
        many[i] = pl_job_start(short_wait, &number[i]);
    }
    for (int i = 0; i < MANY; i += 3) pl_job_cancel(many[i], "one of many");
    for (int i = 0; i < MANY; i++) {
        int cancelled = is_cancelled(many[i]);
        assert(!cancelled || i % 3 == 0);
        if (!cancelled) assert(pl_job_wait(many[i], "one of many") == i);
    }

    for (int tries = 0;; tries++) {   /* everything ended: no place is held and nothing waits */
        pthread_mutex_lock(&pool_mu);
        int quiet = !pool_running && !pool_returning && !queue_waiting;
        pthread_mutex_unlock(&pool_mu);
        if (quiet) break;
        assert(tries < 5000);
        nanosleep(&(struct timespec){0, 1000000}, NULL);
    }
    assert(pl_job_wait(pl_job_start(add_one, &seven), "work") == 8);
    puts("waits gave their places away");
}
