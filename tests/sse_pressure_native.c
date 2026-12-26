/* Exercise the production broadcaster against a real full kernel buffer. */
#include <assert.h>
#include "../runtime/web.c"

int main(void) {
    int slow[2], fast[2], capacity = 4096;
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, slow));
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, fast));
    assert(!setsockopt(slow[0], SOL_SOCKET, SO_SNDBUF, &capacity, sizeof capacity));
    assert(!pl_socket_nonblocking(slow[0], 1));
    assert(!pl_socket_nonblocking(fast[0], 1));
    char fill[4096] = {0}, msg[] = "data: 12\n\n", received[sizeof msg] = {0};
    while (pl_socket_send(slow[0], fill, sizeof fill) > 0) {}
    assert(pl_socket_last_error() == PL_SOCKET_AGAIN);
    Watcher subscribers[] = {{slow[0], NULL}, {fast[0], NULL}};
    watchers = subscribers;
    nwatchers = open_streams = 2;
    pthread_mutex_lock(&mu);
    live_send(msg);
    pthread_mutex_unlock(&mu);
    assert(nwatchers == 2 && open_streams == 2);
    assert(read(fast[1], received, sizeof msg - 1) == sizeof msg - 1);
    assert(!strcmp(received, msg));
    close(slow[1]);
    pthread_mutex_lock(&mu);
    live_send(msg);
    pthread_mutex_unlock(&mu);
    assert(nwatchers == 1 && open_streams == 1 && active_connections == 0 && watchers[0].fd == fast[0]);
    assert(read(fast[1], received, sizeof msg - 1) == sizeof msg - 1);
    assert(!strcmp(received, msg));
    close_stream(fast[0], NULL);
    assert(open_streams == 0 && active_connections == 0);
    close(fast[1]);
    puts("slow SSE watcher skipped, fast watcher receives, closed watcher removed");
}
