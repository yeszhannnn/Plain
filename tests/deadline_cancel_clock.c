#include <pthread.h>
#include <errno.h>
#include <assert.h>

static _Thread_local int clock_failure;
static int failing_clock(clockid_t clock, struct timespec *ts) {
    if (clock_failure && clock == CLOCK_MONOTONIC) { errno = EINVAL; return -1; }
    return clock_gettime(clock, ts);
}
#define clock_gettime failing_clock
#define PLAIN_PRIVATE_TASK_DEADLINE
#include "../runtime/core.c"
#undef clock_gettime

static pthread_mutex_t gate_mu = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t gate_changed = PTHREAD_COND_INITIALIZER;
static int gate_entered, gate_open;
static int64_t block_worker(void *unused) {
    pthread_mutex_lock(&gate_mu);
    gate_entered = 1;
    pthread_cond_signal(&gate_changed);
    while (!gate_open) pthread_cond_wait(&gate_changed, &gate_mu);
    pthread_mutex_unlock(&gate_mu);
    return 17;
}

static void expect_clock(BgJob *task) {
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_job_wait(task, "deadline");
        assert(0 && "clock failure returned a value");
    }
    if (strcmp(error_kind, "clock")) {
        fprintf(stderr, "wrong terminal error after clock failure: %s\n", error_kind);
        exit(1);
    }
}

int main(int argc, char **argv) {
    pl_init(argc, argv);
    BgJob *task = pl_job_start_budget(42, 20000, 20000, 60000);
    pthread_mutex_lock(&pool_mu);
    while (!timers && !task->done) pthread_cond_wait(pool_done, &pool_mu);
    assert(pool_size == 1 && timers == task && task->budget_phase == BUDGET_FIRST);
    pthread_mutex_unlock(&pool_mu);
    BgJob *block = pl_job_start(block_worker, NULL);
    pthread_mutex_lock(&gate_mu);
    while (!gate_entered) pthread_cond_wait(&gate_changed, &gate_mu);
    pthread_mutex_unlock(&gate_mu);

    BgJob *queued = pl_job_start_budget(42, 20000, 20000, 60000);
    pl_job_cancel(queued, "early");
    if (!setjmp(*(jmp_buf *)pl_try_push())) {
        pl_job_wait(queued, "early");
        assert(0 && "early cancellation returned a value");
    }
    assert(!strcmp(error_kind, "cancelled"));
    BgJob *clock_queued = pl_job_start_budget(42, 20000, 20000, 60000);
    clock_failure = 1;
    pl_job_cancel(clock_queued, "queued clock failure");
    expect_clock(clock_queued);
    pl_job_cancel(task, "deadline");
    expect_clock(task);
    clock_failure = 0;
    assert(task->done && !task->cancelled && task->budget_error == BUDGET_CLOCK);
    pthread_mutex_lock(&pool_mu);
    assert(!timers && !timer_count && !task->next && !task->env);
    pthread_mutex_unlock(&pool_mu);
    pl_job_cancel(task, "again");
    expect_clock(task);

    pthread_mutex_lock(&gate_mu);
    gate_open = 1;
    pthread_cond_signal(&gate_changed);
    pthread_mutex_unlock(&gate_mu);
    assert(pl_job_wait(block, "worker") == 17);
    BgJob *replacement = pl_job_start_budget(42, 1, 1, 5000);
    assert(pl_job_wait(replacement, "replacement") == 42);
    pl_job_cancel(replacement, "completed");
    assert(pl_job_wait(replacement, "completed") == 42);
    puts("parked deadline clock error survives cancellation and slot is reusable");
}
