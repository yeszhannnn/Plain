/* TCP transport for the web runtime. No TLS or process/signal handling. */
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
#endif
