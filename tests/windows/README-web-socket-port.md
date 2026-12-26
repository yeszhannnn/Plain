# Native web transport preparation

The listener, accepted socket lifecycle, plain request read/write and timeout
setup in the POSIX web runtime use this transport layer. Socket-bearing fields
use its handle type, including WebSocket peers. Both compilers hash the header
with runtime sources. It does not remove the existing Windows web-app build
guard or enable Windows web applications.

Build and run the probe on Linux:
```sh
cc -std=c11 -Wall -Wextra -Werror tests/windows/web_socket_port.c -o probe
./probe
```

Build on Linux with Zig 0.14.1:
```sh
zig cc -target aarch64-windows-gnu -Wall -Wextra -Werror tests/windows/web_socket_port.c -lws2_32 -o probe-arm64.exe
zig cc -target x86_64-windows-gnu -Wall -Wextra -Werror tests/windows/web_socket_port.c -lws2_32 -o probe-x64.exe
```
Run the corresponding executable on real Windows hardware to exercise the
Windows-specific branches. No native Windows execution is claimed by a cross
build. The probe binds only to loopback, uses an OS-selected port, checks
no-readiness and nonblocking empty receive, peeks, exchanges payloads in both
directions and closes each endpoint exactly once.

## Integration dependencies

1. Complete migration of socket operations that still use POSIX raw descriptors
   in TLS, SSE and WebSocket implementation, keeping file I/O separate. A Windows
   SOCKET is pointer-width; no conversion through int, file-descriptor functions,
   or CRT close. Keep file I/O descriptors distinct.
2. Adapt TLS: the current SSL_set_fd(SSL *, int) dynamic-loading boundary is
   not proof that a pointer-width SOCKET can be passed safely. Design and test
   a Windows-capable TLS BIO transport before enabling HTTPS. Current libs.h
   uses dlopen/dlsym and also needs Windows library resolution.
3. Enable permanent nonblocking mode on SSE or websocket sockets before
   replacing MSG_DONTWAIT. Preserve complete-message, short-write, retry and
   back-pressure handling. On POSIX timed socket reads may signal EAGAIN:
   interpret AGAIN according to the caller's mode, not as a unique timeout.
4. Preserve the current Linux signal self-pipe. Windows needs a console
   shutdown handler and a waitable mechanism that wakes the accept loop,
   e.g. WSAEventSelect plus a stop event, with races and active request
   draining tested. WSAPoll cannot poll a POSIX pipe or arbitrary HANDLE.
   Balance WSAStartup/WSACleanup only after all sockets and threads stop.
5. Port the auxiliary child-process paths (posix_spawn/waitpid, AF_UNIX
   socketpair, descriptor inheritance, /dev/null, /usr/bin/python3, kill)
   and the remaining platform-specific clock/time/file helpers. Preserve
   fail-closed upload checks and child lifecycle/timeout semantics.
6. Wire source list, Windows link dependencies, runtime cache identity and
   both language frontends only when the runtime compiles and support is
   proven. Keep current build guard for incomplete native targets.
7. On real Windows x64, exercise Dispatch without WSL: assign a courier,
   verify another session receives the update, close and restart the
   application, verify assignment persisted. Also run cancellation, slow
   clients, WebSocket/SSE, and security regressions. Cross-compilation alone
   is not acceptance of those behaviors.
