#define _POSIX_C_SOURCE 200809L
#include "../../runtime/web_socket_port.h"
#include <assert.h>
#include <stdio.h>
#ifndef _WIN32
#include <pthread.h>
#include <time.h>
#endif

static pl_socket connect_client(unsigned short port) {
    pl_socket fd = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in address = {0};
    address.sin_family = AF_INET;
    address.sin_port = htons(port);
    address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    assert(fd != PL_SOCKET_INVALID);
    assert(!connect(fd, (struct sockaddr *)&address, sizeof address));
    return fd;
}

#ifdef _WIN32
static DWORD WINAPI signal_stop_thread(LPVOID ignored) {
    (void)ignored;
    Sleep(50);
    pl_accept_request_stop();
    return 0;
}
#else
static void *signal_stop_thread(void *ignored) {
    (void)ignored;
    struct timespec delay = {0, 50000000};
    nanosleep(&delay, NULL);
    assert(!kill(getpid(), SIGTERM));
    return NULL;
}
#endif

int main(int argc, char **argv) {
    (void)argv;
    assert(!pl_socket_startup());
    assert(!pl_accept_stop_setup());
    unsigned short port;
    pl_socket listener = pl_socket_listener(0, 1, &port);
    assert(listener != PL_SOCKET_INVALID);
    pl_socket clients[4], accepted[4];
    struct sockaddr_in address;
    for (int i = 0; i < 4; ++i) {
        clients[i] = connect_client(port);
        assert(pl_accept_wait(listener) == 1);
        accepted[i] = pl_socket_accept(listener, &address);
        assert(accepted[i] != PL_SOCKET_INVALID);
    }
    /* Stop takes priority even if another connection is already pending. */
    if (argc > 1) {
        pl_socket pending = connect_client(port);
        pl_accept_request_stop();
        assert(pl_accept_wait(listener) == 0);
        pl_socket_close(pending);
    } else {
        /* Active clients must not prevent waking an idle accept loop. */
#ifdef _WIN32
        HANDLE worker = CreateThread(NULL, 0, signal_stop_thread, NULL, 0, NULL);
        assert(worker);
#else
        pthread_t worker;
        assert(!pthread_create(&worker, NULL, signal_stop_thread, NULL));
#endif
        assert(pl_accept_wait(listener) == 0);
#ifdef _WIN32
        assert(WaitForSingleObject(worker, 1000) == WAIT_OBJECT_0);
        CloseHandle(worker);
#else
        assert(!pthread_join(worker, NULL));
#endif
    }
    pl_socket_close(listener);
    /* Existing accepted connections survive the accept wakeup. */
    for (int i = 0; i < 4; ++i) {
        char received;
        assert(pl_socket_send(clients[i], "x", 1) == 1);
        assert(pl_socket_receive(accepted[i], &received, 1, 0) == 1 && received == 'x');
        pl_socket_close(accepted[i]);
        pl_socket_close(clients[i]);
    }
    pl_socket_cleanup();
    puts("accept stop and established connection drain ok");
}
