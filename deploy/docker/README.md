# Dispatch runtime container candidate

This preparation does not build or run Docker. On each native Linux x86-64
or AArch64 release runner, extract a digest-verified matching Plain release
package (see .github/workflows/release.yml). Use its bundled compiler:

    /path/to/verified/plain/bin/plain build examples/apps/dispatch.eng -o /tmp/dispatch
    sha256sum /tmp/dispatch
    readelf -h -d /tmp/dispatch

The observed x86-64 ELF uses glibc/libm and the glibc ELF interpreter.
The GC is linked (defined GC_init and GC_malloc symbols); SQLite is loaded
at runtime via dlopen (runtime/libs.h). The recipe therefore installs an
explicit maintainer-supplied exact version of libsqlite3-0. The Debian
repository must still provide that version; no package is downloaded by
the context generator. Verify the dynamic and runtime-loaded dependencies
on both native architectures before selecting the glibc base. Supply a
trusted digest rather than a mutable base tag. The host tool prepares
a separate build context; it checks the executable hash, ELF machine and file-backed executable entry point
before copying, but is not a deep ELF validity or provenance validator.

    python3 deploy/docker/context.py --app /tmp/dispatch --arch amd64 --sha256 SHA256 --base debian:bookworm-slim@sha256:TRUSTED_DIGEST --sqlite-version EXACT_DEBIAN_VERSION /tmp/dispatch-context

Run the printed build command from the generated context. Supply
the trusted multiarch digest and exact SQLite package version when generating the context. For ARM64, compile on an ARM64 runner and
use --arch arm64. Do not reuse the amd64 executable. Build images with the
verified native release package for each architecture; this candidate
provides the runtime context, not yet a separate compiler container image.

In a clean Docker environment, use a fresh *named* volume; the image
creates /data owned by UID/GID 10001. Existing bind mounts must be writable
by this user, and must not hold unrelated files.

    docker volume create plain-dispatch-test
    docker run -d --name plain-dispatch-test -p 127.0.0.1:18080:8080 -v plain-dispatch-test:/data plain-dispatch:test
    curl --fail http://127.0.0.1:18080/health

Sign up through Dispatch and assign Eli Novak to DLV-1048. Stop with
SIGTERM, inspect the exit code (must be 0), remove the stopped container,
and run the same command with the same volume again. Sign in and verify
the assignment survived. The relative dispatch.db and session files lie
in /data. Do not delete the volume. Repeat on a native arm64 Docker host;
verify architecture, UID, health, exit code and persisted assignment.

Local shutdown regression (not a container acceptance): with the Linux
native toolchain, run:

    PLAIN_DOCKER_TEST_NATIVE=1 python3 -m unittest discover -s tests -p test_web_shutdown_readers.py -v

This builds generated native entrypoints, holds accepted partial HTTP headers
and bodies, sends SIGTERM, and checks that a complete already-admitted rule
finishes and saves its state. A separate Dispatch run verifies assignment
persistence after restarting the executable against the same local data
directory. Set PLAIN_SHUTDOWN_COMPILER to a matching native Rust compiler
to repeat the test through that frontend. In a real container, repeat with
its fresh named volume, UID/GID and architecture checks; the local subprocess
test does not exercise Docker.
