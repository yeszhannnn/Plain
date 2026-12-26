"""Prepare a local, architecture-specific Dispatch image context (no registry access)."""
import argparse
import hashlib
import os
import stat
from pathlib import Path
import re
import struct
import sys

MACHINES = {"amd64": 62, "arm64": 183}
MAX_APP_BYTES = 256 * 1024 * 1024
DOCKERFILE = """FROM {base}
ARG TARGETARCH
ARG APP_ARCH
ARG APP_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends libsqlite3-0={sqlite_version} && rm -rf /var/lib/apt/lists/*
COPY dispatch /opt/plain/dispatch
RUN test "$TARGETARCH" = "$APP_ARCH" && \\
    echo "$APP_SHA256  /opt/plain/dispatch" | sha256sum -c - && \\
    chmod 0555 /opt/plain/dispatch && mkdir /data && chown 10001:10001 /data
USER 10001:10001
WORKDIR /data
VOLUME ["/data"]
ENV PORT=8080
EXPOSE 8080
STOPSIGNAL SIGTERM
ENTRYPOINT ["/opt/plain/dispatch"]
"""

def checked_app(path, arch, expected):
    if not sys.platform.startswith("linux"):
        raise ValueError("prepare the context on the native Linux release runner")
    if arch not in MACHINES:
        raise ValueError("unsupported architecture")
    if not re.fullmatch("[a-f0-9]{64}", expected):
        raise ValueError("expected lowercase SHA-256")
    # Reject a symlink or device even if its contents happen to match.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError("app must be a regular non-symlink file")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("app must be a regular non-symlink file")
        if not 64 <= info.st_size <= MAX_APP_BYTES:
            raise ValueError("app exceeds size bounds")
        data = source.read(MAX_APP_BYTES + 1)
        if len(data) != info.st_size or len(data) > MAX_APP_BYTES:
            raise ValueError("app changed while reading or exceeds size bounds")
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("SHA-256 mismatch")
    # ELF64, little-endian, current version; ET_EXEC or ET_DYN (PIE)
    if (len(data) < 64 or data[:7] != b"\x7fELF\x02\x01\x01"
            or struct.unpack_from("<H", data, 16)[0] not in (2, 3)
            or struct.unpack_from("<H", data, 18)[0] != MACHINES[arch]):
        raise ValueError("ELF architecture/type mismatch")
    # An ET_DYN shared library or a truncated executable can match the
    # machine and digest yet have no launchable entry point. Require a
    # conventional ELF64 program-header table and a file-backed executable
    # PT_LOAD containing the entry. This is not a complete loader validator.
    version, entry, phoff = struct.unpack_from("<IQQ", data, 20)
    ehsize, phentsize, phnum = struct.unpack_from("<HHH", data, 52)
    if (version != 1 or ehsize != 64 or phentsize != 56 or not 1 <= phnum < 0xffff
            or phoff < ehsize or phoff + phnum * phentsize > len(data) or entry == 0):
        raise ValueError("ELF executable headers or entry point invalid")
    entry_backed = False
    for offset in range(phoff, phoff + phnum * phentsize, phentsize):
        kind, flags, start, address, _, filesz, memsz, _ = struct.unpack_from("<IIQQQQQQ", data, offset)
        if kind != 1:  # PT_LOAD
            continue
        if filesz > memsz or start + filesz > len(data):
            raise ValueError("ELF load segment exceeds file or memory bounds")
        if flags & 1 and address <= entry < address + filesz:  # PF_X
            entry_backed = True
    if not entry_backed:
        raise ValueError("ELF entry point is not in a file-backed executable segment")
    return data

def checked_base(base):
    # Deliberately constrain this recipe to the documented glibc base.
    if not re.fullmatch(r"debian:bookworm-slim@sha256:[a-f0-9]{64}", base):
        raise ValueError("base must be debian:bookworm-slim pinned by lowercase SHA-256")
    return base

def prepare(app, arch, expected, base, sqlite_version, destination):
    base = checked_base(base)
    if not re.fullmatch(r"[0-9][0-9A-Za-z.+:~\-]{0,127}", sqlite_version):
        raise ValueError("SQLite must have an exact Debian package version")
    data = checked_app(app, arch, expected)
    destination.mkdir(mode=0o700, parents=False, exist_ok=False)
    created = []
    try:
        binary = destination / "dispatch"
        with binary.open("xb") as out:
            created.append(binary)
            out.write(data)
        if hashlib.sha256(binary.read_bytes()).hexdigest() != expected:
            raise ValueError("copied app SHA-256 mismatch")
        dockerfile = destination / "Dockerfile"
        with dockerfile.open("x", encoding="utf-8") as out:
            created.append(dockerfile)
            out.write(DOCKERFILE.replace("{base}", base).replace("{sqlite_version}", sqlite_version))
    except BaseException:
        for path in reversed(created):
            path.unlink(missing_ok=True)
        destination.rmdir()
        raise
    print(f"docker buildx build --platform linux/{arch} --build-arg APP_ARCH={arch} "
          f"--build-arg APP_SHA256={expected} --load -t plain-dispatch:test .")

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--app", type=Path, required=True)
    p.add_argument("--arch", choices=MACHINES, required=True)
    p.add_argument("--sha256", required=True)
    p.add_argument("--base", required=True)
    p.add_argument("--sqlite-version", required=True)
    p.add_argument("destination", type=Path)
    a = p.parse_args()
    prepare(a.app, a.arch, a.sha256, a.base, a.sqlite_version, a.destination)
