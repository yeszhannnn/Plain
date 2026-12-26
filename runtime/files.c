#if !defined(_WIN32) && !defined(__wasi__)
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include <unistd.h>
#include <fcntl.h>
#elif defined(_WIN32)
#include <windows.h>
#include <io.h>
#include <fcntl.h>
#endif
#include <stdlib.h>
#include <errno.h>
/* Files: read a whole file, write or add lines, check and delete. */
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

#include "plain_rt.h"

/* Session snapshots are staged in the destination directory. A failed write
 * or close must never replace the last successfully saved image. */
int pl_memory_write_file(const char *path, const char *image, size_t n) {
#ifdef __wasi__
    (void)path; (void)image; (void)n;
    return 0;
#else
    static const char suffix[] = ".tmp-XXXXXX";
    size_t len = strlen(path);
    if (len > SIZE_MAX - sizeof suffix) return 0;
    char *stage = malloc(len + sizeof suffix);
    if (!stage) return 0;
    memcpy(stage, path, len);
    memcpy(stage + len, suffix, sizeof suffix);
#ifdef _WIN32
    int fd = -1;
    for (int attempt = 0; attempt < 16; ++attempt) {
        memcpy(stage + len, suffix, sizeof suffix);
        if (_mktemp_s(stage, len + sizeof suffix)) break;
        fd = _open(stage, _O_WRONLY | _O_CREAT | _O_EXCL | _O_BINARY | _O_NOINHERIT,
                   _S_IREAD | _S_IWRITE);
        if (fd >= 0 || errno != EEXIST) break;
    }
#else
    int fd = mkstemp(stage);
#endif
    if (fd < 0) { free(stage); return 0; }
    int ok = 0;
#ifdef _WIN32
    FILE *f = _fdopen(fd, "wb");
#else
    FILE *f = fcntl(fd, F_SETFD, FD_CLOEXEC) < 0 ? NULL : fdopen(fd, "wb");
#endif
    if (!f) close(fd);
    else {
        ok = fwrite(image, 1, n, f) == n && !ferror(f);
        if (fclose(f)) ok = 0;
    }
    if (ok) {
#ifdef _WIN32
        /* Like POSIX rename, replace on the same volume. Never copy or
         * delete the old destination first. Match the CRT's path encoding. */
        ok = MoveFileExA(stage, path, MOVEFILE_REPLACE_EXISTING) != 0;
#else
        ok = rename(stage, path) == 0;
#endif
    }
    if (!ok) remove(stage);
    free(stage);
    return ok;
#endif
}

char *pl_file_read(const char *path) {
    FILE *f = fopen(nz(path), "rb");
    if (!f) {
#ifdef __wasi__
        pl_fail_kind("file", "I can't read the file \"%s\". Check the path and the WASI host's preopened directories.", nz(path));
#else
        pl_fail_kind("file", "I can't read the file \"%s\".", nz(path));
#endif
    }
    Buf b = {0};
#ifdef __wasi__
    /* The default WASI stack is only 64 KiB; a full-page automatic buffer
     * can exhaust it before even reporting a failed open. */
    char chunk[4096];
#else
    char chunk[65536];
#endif
    size_t n;
    while ((n = fread(chunk, 1, sizeof chunk, f)) > 0) buf_put(&b, chunk, n);
    fclose(f);
    return buf_take(&b);
}

void pl_file_write(const char *path, const char *text, int32_t append) {
    FILE *f = fopen(nz(path), append ? "ab" : "wb");
    if (!f) {
#ifdef __wasi__
        pl_fail_kind("file", "I can't write to the file \"%s\". Check that the WASI host preopens a writable directory.", nz(path));
#else
        pl_fail_kind("file", "I can't write to the file \"%s\".", nz(path));
#endif
    }
    text = nz(text);
    size_t n = strlen(text);
    fwrite(text, 1, n, f);
    if (!n || text[n - 1] != '\n') fputc('\n', f);
    fclose(f);
}

int32_t pl_file_exists(const char *path) {
    struct stat st;
    return stat(nz(path), &st) == 0 && S_ISREG(st.st_mode);
}

void pl_file_delete(const char *path) {
    if (pl_file_exists(path) && remove(nz(path)) != 0) pl_fail_kind("file", "I can't delete the file \"%s\".", nz(path));
}

/* Stage beside the destination. Publication never replaces an existing entry.
 * Close everything before pl_fail_kind can unwind to a Plain handler. */
void pl_file_copy(const char *src, const char *dst, int64_t size, int64_t limit) {
#ifndef __wasi__
    if (size > 0 && size <= 1048576 && limit >= 0) {
        FILE *in = fopen(nz(src), "rb");
        dst = nz(dst);
        static const char pattern[] = ".plain-copy-XXXXXX";
#ifdef _WIN32
        /* Appending to the full destination keeps the stage on its volume
         * and in its directory, including drive-relative paths. */
        size_t prefix = strlen(dst);
#else
        const char *slash = strrchr(dst, '/');
        size_t prefix = slash ? (size_t)(slash - dst + 1) : 0;
#endif
        char *tmp = prefix <= SIZE_MAX - sizeof pattern ? malloc(prefix + sizeof pattern) : NULL;
        unsigned char *buf = malloc((size_t)size);
        int ok = 0;
        if (in && tmp && buf) {
            memcpy(tmp, dst, prefix);
#ifdef _WIN32
            int fd = -1;
            for (int attempt = 0; attempt < 16; ++attempt) {
                memcpy(tmp + prefix, pattern, sizeof pattern);
                if (_mktemp_s(tmp, prefix + sizeof pattern)) break;
                fd = _open(tmp, _O_WRONLY | _O_CREAT | _O_EXCL | _O_BINARY | _O_NOINHERIT,
                           _S_IREAD | _S_IWRITE);
                if (fd >= 0 || errno != EEXIST) break;
            }
#else
            memcpy(tmp + prefix, pattern, sizeof pattern);
            int fd = mkstemp(tmp);
#endif
            if (fd >= 0) {
#ifdef _WIN32
                FILE *out = _fdopen(fd, "wb");
                if (!out) _close(fd);
#else
                FILE *out = fdopen(fd, "wb");
                if (!out) close(fd);
#endif
                else {
                    ok = 1;
                    while (limit) {
                        size_t want = (size_t)(limit < size ? limit : size);
                        size_t n = fread(buf, 1, want, in);
                        /* A full count need not mean the stream is error-free. */
                        if (ferror(in) || fwrite(buf, 1, n, out) != n || ferror(out)) {
                            ok = 0;
                            break;
                        }
                        limit -= (int64_t)n;
                        if (n < want) {
                            ok = feof(in);
                            break;
                        }
                    }
                    if (fclose(out)) ok = 0;
                }
                if (fclose(in)) ok = 0;
                in = NULL;
#ifdef _WIN32
                /* Same-volume rename without REPLACE_EXISTING or COPY_ALLOWED. */
                if (ok) ok = MoveFileExA(tmp, dst, 0) != 0;
                if (!ok) remove(tmp);
#else
                if (ok) ok = link(tmp, dst) == 0;
                unlink(tmp);
#endif
            }
        }
        if (in) fclose(in);
        free(buf);
        free(tmp);
        if (ok) return;
    }
#endif
    pl_fail_kind("file", "I can't copy the file.");
}
