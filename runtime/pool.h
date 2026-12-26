/* Open connections to PostgreSQL and MySQL that wait for their next use, so a page doesn't sign in to the database again
 * for every query. A connection in use belongs to one thread; an idle one is taken by the first that needs its address. */
#ifndef PL_POOL_H
#define PL_POOL_H
#include <time.h>
#define POOL_IDLE 16            /* idle connections kept at most */
#define POOL_SECONDS 300        /* an idle connection is closed after this */

typedef struct {
    char *target;
    void *conn;
    void (*close)(void *);
    time_t since;
} Idle;

static Idle pool[POOL_IDLE];
static int pool_n;
static pthread_mutex_t pool_lock = PTHREAD_MUTEX_INITIALIZER;

/* An idle connection to this address (the last one used), or NULL; *idle: the seconds it has waited. */
static void *pool_take(const char *target, int *idle) {
    void *found = NULL;
    Idle old[POOL_IDLE];
    int n_old = 0, kept = 0, at = -1;
    time_t now = time(NULL);
    pthread_mutex_lock(&pool_lock);
    for (int i = 0; i < pool_n; i++) {
        if (now - pool[i].since > POOL_SECONDS) old[n_old++] = pool[i];
        else pool[kept++] = pool[i];
    }
    pool_n = kept;
    for (int i = pool_n - 1; i >= 0 && at < 0; i--)
        if (!strcmp(pool[i].target, target)) at = i;
    if (at >= 0) {
        found = pool[at].conn;
        *idle = (int)(now - pool[at].since);
        free(pool[at].target);
        memmove(pool + at, pool + at + 1, (size_t)(--pool_n - at) * sizeof *pool);
    }
    pthread_mutex_unlock(&pool_lock);
    for (int i = 0; i < n_old; i++) old[i].close(old[i].conn), free(old[i].target);
    return found;
}

static void pool_put(const char *target, void *conn, void (*close)(void *)) {
    Idle out = {0};
    char *name = strdup(target);
    if (!name) { close(conn); return; }
    pthread_mutex_lock(&pool_lock);
    if (pool_n == POOL_IDLE) {
        out = pool[0];
        memmove(pool, pool + 1, (size_t)--pool_n * sizeof *pool);
    }
    pool[pool_n++] = (Idle){name, conn, close, time(NULL)};
    pthread_mutex_unlock(&pool_lock);
    if (out.conn) out.close(out.conn), free(out.target);
}
#endif
