#define _POSIX_C_SOURCE 200809L
#include "../../runtime/web_socket_port.h"
#include <stdio.h>
#include <string.h>
/* Actual listener, loopback peer, empty-read and bidirectional payload. */
#define CHECK(expr) do { if (!(expr)) { fprintf(stderr, "line %d failed\n", __LINE__); goto fail; } } while (0)
int main(void) {
    if (pl_socket_startup()) return 1;
    pl_socket listener = PL_SOCKET_INVALID, peer = PL_SOCKET_INVALID, accepted = PL_SOCKET_INVALID;
    unsigned short port = 0;
    short events = 0;
    struct sockaddr_in addr = {0};
    char buf[8] = {0};
#ifndef _WIN32
    /* Plain sockets suppress SIGPIPE per-send when the host supports it;
       the TLS library requires the existing process-wide fallback. */
    CHECK(signal(SIGPIPE, SIG_DFL) != SIG_ERR);
    pl_socket_configure_sigpipe(0);
    struct sigaction state;
    CHECK(!sigaction(SIGPIPE, NULL, &state));
#ifdef MSG_NOSIGNAL
    CHECK(state.sa_handler == SIG_DFL);
#else
    CHECK(state.sa_handler == SIG_IGN);
#endif
    int broken[2];
    CHECK(!socketpair(AF_UNIX, SOCK_STREAM, 0, broken));
    close(broken[1]);
    CHECK(pl_socket_send(broken[0], "x", 1) < 0 && errno == EPIPE);
    pl_socket_configure_sigpipe(1);
    CHECK(!sigaction(SIGPIPE, NULL, &state) && state.sa_handler == SIG_IGN);
    CHECK(send(broken[0], "x", 1, 0) < 0 && errno == EPIPE);
    close(broken[0]);
#else
    pl_socket_configure_sigpipe(0);
    pl_socket_configure_sigpipe(1);
#endif
    CHECK((listener=pl_socket_listener(0,1,&port)) != PL_SOCKET_INVALID && port);
    CHECK(pl_socket_wait(listener,0,1,&events)==0 && events==0);
    CHECK((peer=socket(AF_INET,SOCK_STREAM,0))!=PL_SOCKET_INVALID);
    addr.sin_family=AF_INET; addr.sin_port=htons(port); addr.sin_addr.s_addr=htonl(INADDR_LOOPBACK);
    CHECK(!connect(peer,(struct sockaddr *)&addr,sizeof addr));
    CHECK(pl_socket_wait(listener,0,1000,&events)>0 && (events&POLLIN));
    CHECK((accepted=pl_socket_accept(listener,&addr))!=PL_SOCKET_INVALID);
    CHECK(!pl_socket_timeout(accepted,1000));
    CHECK(!pl_socket_nonblocking(accepted,1));
    CHECK(pl_socket_receive(accepted,buf,1,0)<0 && pl_socket_last_error()==PL_SOCKET_AGAIN);
    CHECK(!pl_socket_nonblocking(accepted,0));
    CHECK(pl_socket_send(peer,"plain",5)==5);
    CHECK(pl_socket_wait(accepted,0,1000,&events)>0 && (events&POLLIN));
    CHECK(pl_socket_receive(accepted,buf,5,1)>0);
    size_t used=0;
    while(used<5){ptrdiff_t n=pl_socket_receive(accepted,buf+used,5-used,0);CHECK(n>0);used+=(size_t)n;}
    CHECK(!memcmp(buf,"plain",5));
    CHECK(pl_socket_send(accepted,"ok",2)==2);
    used=0;
    while(used<2){ptrdiff_t n=pl_socket_receive(peer,buf+used,2-used,0);CHECK(n>0);used+=(size_t)n;}
    CHECK(!memcmp(buf,"ok",2));
    pl_socket_close(accepted); pl_socket_close(peer); pl_socket_close(listener); pl_socket_cleanup();
    puts("transport ok"); return 0;
fail:
    pl_socket_close(accepted); pl_socket_close(peer); pl_socket_close(listener); pl_socket_cleanup();
    return 1;
}
