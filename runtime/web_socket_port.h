/* TCP transport for the web runtime. No TLS or subprocess handling. */
#ifndef PLAIN_WEB_SOCKET_PORT_H
#define PLAIN_WEB_SOCKET_PORT_H
#include <stddef.h>
#include <limits.h>
#ifdef _WIN32
#include <winsock2.h>
#include <ws2tcpip.h>
typedef SOCKET pl_socket;
#define PL_SOCKET_INVALID INVALID_SOCKET
#else
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
typedef int pl_socket;
#define PL_SOCKET_INVALID (-1)
#endif

typedef enum {
    PL_SOCKET_OK, PL_SOCKET_INTERRUPTED, PL_SOCKET_AGAIN, PL_SOCKET_TIMEOUT,
    PL_SOCKET_OTHER
} pl_socket_error;

static inline pl_socket_error pl_socket_last_error(void) {
#ifdef _WIN32
    switch (WSAGetLastError()) {
    case WSAEINTR: return PL_SOCKET_INTERRUPTED;
    case WSAEWOULDBLOCK: return PL_SOCKET_AGAIN;
    case WSAETIMEDOUT: return PL_SOCKET_TIMEOUT;
    default: return PL_SOCKET_OTHER;
    }
#else
    switch (errno) {
    case EINTR: return PL_SOCKET_INTERRUPTED;
    case EAGAIN: return PL_SOCKET_AGAIN;
#if EWOULDBLOCK != EAGAIN
    case EWOULDBLOCK: return PL_SOCKET_AGAIN;
#endif
    case ETIMEDOUT: return PL_SOCKET_TIMEOUT;
    default: return PL_SOCKET_OTHER;
    }
#endif
}

static inline int pl_socket_startup(void) {
#ifdef _WIN32
    WSADATA data;
    int result = WSAStartup(MAKEWORD(2,2), &data);
    if (result) return -1;
    if (data.wVersion != MAKEWORD(2,2)) {
        WSACleanup();
        return -1;
    }
#endif
    return 0;
}

/* TLS's socket writes are outside pl_socket_send's MSG_NOSIGNAL guard.
 * Preserve the site's POSIX policy, but Winsock has no SIGPIPE signal. */
static inline void pl_socket_configure_sigpipe(int tls) {
#ifdef _WIN32
    (void)tls;
#elif defined(MSG_NOSIGNAL)
    if (tls) signal(SIGPIPE, SIG_IGN);
#else
    (void)tls;
    signal(SIGPIPE, SIG_IGN);
#endif
}

static inline void pl_socket_cleanup(void) {
#ifdef _WIN32
    WSACleanup();
#endif
}

static inline void pl_socket_close(pl_socket fd) {
    if (fd == PL_SOCKET_INVALID) return;
#ifdef _WIN32
    closesocket(fd);
#else
    close(fd);
#endif
}

/* Interrupt a blocked read or handshake without closing the descriptor.
 * The connection's owner remains responsible for close and TLS cleanup. */
static inline void pl_socket_interrupt(pl_socket fd) {
#ifdef _WIN32
    shutdown(fd, SD_BOTH);
#else
    shutdown(fd, SHUT_RDWR);
#endif
}

static inline int pl_socket_nonblocking(pl_socket fd, int enabled) {
#ifdef _WIN32
    u_long mode = enabled != 0;
    return ioctlsocket(fd, FIONBIO, &mode);
#else
    int flags = fcntl(fd, F_GETFL);
    return flags < 0 ? -1 : fcntl(fd, F_SETFL,
        enabled ? flags | O_NONBLOCK : flags & ~O_NONBLOCK);
#endif
}

static inline int pl_socket_timeout(pl_socket fd, unsigned ms) {
#ifdef _WIN32
    DWORD timeout = ms;
    const char *value = (const char *)&timeout;
#else
    struct timeval timeout = { ms / 1000, (ms % 1000) * 1000 };
    const void *value = &timeout;
#endif
    if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, value, sizeof timeout)) return -1;
    return setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, value, sizeof timeout);
}

/* Use exclusive bind on Windows, whose SO_REUSEADDR has different semantics.
 * No inheritable sockets: Windows child creation must not retain the server. */
static inline pl_socket pl_socket_listener(unsigned short port, int loopback,
                                           unsigned short *actual_port) {
#ifdef _WIN32
    pl_socket fd = WSASocketW(AF_INET, SOCK_STREAM, IPPROTO_TCP, NULL, 0,
                             WSA_FLAG_OVERLAPPED | WSA_FLAG_NO_HANDLE_INHERIT);
#else
    pl_socket fd = socket(AF_INET, SOCK_STREAM, 0);
#endif
    if (fd == PL_SOCKET_INVALID) return fd;
    int one = 1;
#ifdef _WIN32
    if (setsockopt(fd, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, (const char *)&one, sizeof one)) goto fail;
#else
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one)) goto fail;
#ifdef SO_NOSIGPIPE
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one)) goto fail;
#endif
#endif
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(loopback ? INADDR_LOOPBACK : INADDR_ANY);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) || listen(fd, 64)) goto fail;
#ifdef _WIN32
    /* An abort between readiness and accept must not block shutdown. */
    if (pl_socket_nonblocking(fd, 1)) goto fail;
#endif
    socklen_t len = sizeof addr;
    if (getsockname(fd, (struct sockaddr *)&addr, &len)) goto fail;
    *actual_port = ntohs(addr.sin_port);
    return fd;
fail:
    pl_socket_close(fd);
    return PL_SOCKET_INVALID;
}

static inline pl_socket pl_socket_accept(pl_socket server, struct sockaddr_in *addr) {
    socklen_t len = sizeof *addr;
    pl_socket fd = accept(server, (struct sockaddr *)addr, &len);
    if (fd == PL_SOCKET_INVALID) return fd;
#ifdef _WIN32
    /* Windows accept inherits listener mode, HTTP requests expect blocking. */
    if (pl_socket_nonblocking(fd, 0)) {
        int saved = WSAGetLastError();
        pl_socket_close(fd);
        WSASetLastError(saved);
        return PL_SOCKET_INVALID;
    }
    if (!SetHandleInformation((HANDLE)fd, HANDLE_FLAG_INHERIT, 0)) {
        pl_socket_close(fd);
        WSASetLastError(WSAEACCES);
        return PL_SOCKET_INVALID;
    }
#else
    if (fcntl(fd, F_SETFD, FD_CLOEXEC) < 0) {
        int saved = errno;
        pl_socket_close(fd);
        errno = saved;
        return PL_SOCKET_INVALID;
    }
#ifdef SO_NOSIGPIPE
    int one = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one)) {
        int saved = errno;
        pl_socket_close(fd);
        errno = saved;
        return PL_SOCKET_INVALID;
    }
#endif
#endif
    return fd;
}

/* The pager and streaming paths must set permanent nonblocking mode explicitly
 * before using this transport. No pretending Windows has MSG_DONTWAIT. */
static inline ptrdiff_t pl_socket_send(pl_socket fd, const void *bytes, size_t n) {
    int count = n > INT_MAX ? INT_MAX : (int)n;
#ifdef _WIN32
    return send(fd, (const char *)bytes, count, 0);
#else
#ifdef MSG_NOSIGNAL
    return send(fd, bytes, count, MSG_NOSIGNAL);
#else
    return send(fd, bytes, count, 0);
#endif
#endif
}

static inline ptrdiff_t pl_socket_receive(pl_socket fd, void *bytes, size_t n, int peek) {
    int count = n > INT_MAX ? INT_MAX : (int)n;
#ifdef _WIN32
    return recv(fd, (char *)bytes, count, peek ? MSG_PEEK : 0);
#else
    return recv(fd, bytes, count, peek ? MSG_PEEK : 0);
#endif
}

/* One socket's readiness with finite or infinite timeout. Windows WSAPoll
 * observes sockets, not POSIX pipes. A shutdown event is not included. */
static inline int pl_socket_wait(pl_socket fd, int write_ready, int timeout_ms,
                                 short *events) {
#ifdef _WIN32
    WSAPOLLFD pollfd = {fd, write_ready ? POLLOUT : POLLIN, 0};
    int result = WSAPoll(&pollfd, 1, timeout_ms);
#else
    struct pollfd pollfd = {fd, write_ready ? POLLOUT : POLLIN, 0};
    int result = poll(&pollfd, 1, timeout_ms);
#endif
    *events = pollfd.revents;
    return result;
}
/* Nothing more goes out; the other side sees the end once it has read what did. */
static inline void pl_socket_end_sending(pl_socket fd) {
#ifdef _WIN32
    shutdown(fd, SD_SEND);
#else
    shutdown(fd, SHUT_WR);
#endif
}

/* Many sockets at once, for one thread that serves them all; another thread wakes it. Windows can't poll a pipe, so there
 * it looks again after a moment. */
#ifdef _WIN32
typedef WSAPOLLFD pl_pollfd;
static inline int pl_wake_setup(void) { return 0; }
static inline void pl_wake(void) {}
static inline void pl_wait_or_wake(pl_pollfd *fds, unsigned n, int timeout_ms) {
    if (timeout_ms > 25) timeout_ms = 25;
    if (!n) Sleep((DWORD)timeout_ms);
    else WSAPoll(fds, n, timeout_ms);
}
#else
typedef struct pollfd pl_pollfd;
static int pl_wake_pipe[2];
static inline int pl_wake_setup(void) {
    if (pipe(pl_wake_pipe)) return -1;
    for (int i = 0; i < 2; i++)
        if (fcntl(pl_wake_pipe[i], F_SETFL, O_NONBLOCK) < 0 || fcntl(pl_wake_pipe[i], F_SETFD, FD_CLOEXEC) < 0) return -1;
    return 0;
}
static inline void pl_wake(void) {
    ssize_t ignored = write(pl_wake_pipe[1], "x", 1);
    (void)ignored;
}
/* room for one more after the n: the pipe */
static inline void pl_wait_or_wake(pl_pollfd *fds, unsigned n, int timeout_ms) {
    char seen[64];
    fds[n] = (pl_pollfd){pl_wake_pipe[0], POLLIN, 0};
    if (poll(fds, n + 1, timeout_ms) < 0) for (unsigned i = 0; i <= n; i++) fds[i].revents = 0;
    while (read(pl_wake_pipe[0], seen, sizeof seen) == sizeof seen) {}
}
#endif
/* Process-lifetime accept wakeup. On POSIX a signal handler writes only to a
 * nonblocking pipe; Windows console control handlers set a flag instead.
 * The latter intentionally handles only Ctrl+C and Ctrl+Break: Windows may
 * terminate a process during console close/logoff without allowing a drain. */
#ifdef _WIN32
static volatile LONG pl_accept_stopping;
static inline void pl_accept_request_stop(void) {
    InterlockedExchange(&pl_accept_stopping, 1);
}
static BOOL WINAPI pl_accept_console_stop(DWORD event) {
    if (event != CTRL_C_EVENT && event != CTRL_BREAK_EVENT) return FALSE;
    pl_accept_request_stop();
    return TRUE;
}
static inline int pl_accept_stop_setup(void) {
    return SetConsoleCtrlHandler(pl_accept_console_stop, TRUE) ? 0 : -1;
}
static inline int pl_accept_wait(pl_socket listener) {
    for (;;) {
        if (InterlockedCompareExchange(&pl_accept_stopping, 0, 0)) return 0;
        short events;
        int n = pl_socket_wait(listener, 0, 50, &events);
        if (InterlockedCompareExchange(&pl_accept_stopping, 0, 0)) return 0;
        if (n < 0 && pl_socket_last_error() == PL_SOCKET_INTERRUPTED) continue;
        if (n == 0) continue;
        return n > 0 && (events & POLLIN) ? 1 : -1;
    }
}
#else
static int pl_accept_stop_pipe[2];
static inline void pl_accept_request_stop(void) {
    int saved = errno;
    ssize_t ignored = write(pl_accept_stop_pipe[1], "x", 1);
    (void)ignored;
    errno = saved;
}
static void pl_accept_signal_stop(int signum) {
    (void)signum;
    pl_accept_request_stop();
}
static inline int pl_accept_stop_setup(void) {
    if (pipe(pl_accept_stop_pipe)) return -1;
    if (fcntl(pl_accept_stop_pipe[1], F_SETFL, O_NONBLOCK) < 0 ||
        fcntl(pl_accept_stop_pipe[0], F_SETFD, FD_CLOEXEC) < 0 ||
        fcntl(pl_accept_stop_pipe[1], F_SETFD, FD_CLOEXEC) < 0) {
        int saved = errno;
        close(pl_accept_stop_pipe[0]);
        close(pl_accept_stop_pipe[1]);
        errno = saved;
        return -1;
    }
    struct sigaction stop = {0};
    stop.sa_handler = pl_accept_signal_stop;
    sigemptyset(&stop.sa_mask);
    if (sigaction(SIGTERM, &stop, NULL)) {
        int saved = errno;
        close(pl_accept_stop_pipe[0]);
        close(pl_accept_stop_pipe[1]);
        errno = saved;
        return -1;
    }
    /* Once a handler is installed the pipe must remain valid for the life
       of the process, even on fatal failure to install the second handler. */
    if (sigaction(SIGINT, &stop, NULL)) return -1;
    return 0;
}
static inline int pl_accept_wait(pl_socket listener) {
    struct pollfd ready[] = {{pl_accept_stop_pipe[0], POLLIN, 0}, {listener, POLLIN, 0}};
    for (;;) {
        int n = poll(ready, 2, -1);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0) return -1;
        if (ready[0].revents) return 0;
        return ready[1].revents & POLLIN ? 1 : -1;
    }
}
#endif
#endif
