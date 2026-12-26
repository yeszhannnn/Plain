/* Linux native regression: exercise the production writer with real kernel backpressure. */
#include <assert.h>
#include "../runtime/web.c"

static unsigned char payload[1048576], received[sizeof payload];

static void *drain_after_delay(void *arg) {
    int fd = *(int *)arg;
    usleep(40000);
    for (size_t n = 0; n < sizeof received;) {
        ssize_t got = read(fd, received + n, sizeof received - n);
        if (got < 0 && errno == EINTR) continue;
        assert(got > 0);
        n += (size_t)got;
    }
    return NULL;
}

int main(void) {
    int pair[2], capacity = 4096;
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, pair));
    assert(!setsockopt(pair[0], SOL_SOCKET, SO_SNDBUF, &capacity, sizeof capacity));
    assert(!pl_socket_nonblocking(pair[0], 1));
    for (size_t i = 0; i < sizeof payload; ++i) payload[i] = (unsigned char)(i % 251);
    pthread_t reader;
    assert(!pthread_create(&reader, NULL, drain_after_delay, &pair[1]));
    assert(ws_write(pair[0], payload, sizeof payload, monotonic_seconds() + 5));
    assert(!pthread_join(reader, NULL));
    assert(!memcmp(payload, received, sizeof received));

    double start = monotonic_seconds();
    assert(!ws_write(pair[0], payload, sizeof payload, start + 0.1));
    double elapsed = monotonic_seconds() - start;
    assert(elapsed >= 0.1 && elapsed < 2);
    close(pair[1]);
    assert(!ws_write(pair[0], payload, 1, monotonic_seconds() + 1));
    close(pair[0]);
    puts("backpressure, write deadline and disconnected peer ok");
}
