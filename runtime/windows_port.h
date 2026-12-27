/* What the site, network and database runtime calls on Linux and macOS, for Windows.
 *
 * Every source of a program that has a site, reaches the network or uses a database includes this first, so the
 * code reads the same for every system. Nothing here for the others. */
#ifndef PL_WINDOWS_PORT_H
#define PL_WINDOWS_PORT_H
#ifdef _WIN32

#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0A00
#endif
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
#include <direct.h>
#include <errno.h>
#include <fcntl.h>
#include <io.h>
#include <limits.h>
#include <process.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>

/* ── errors ── */

/* No frame is given, so a jump out of a rule does not unwind the program's own functions on the way. */
#if defined(__x86_64__)
#undef setjmp
#define setjmp(place) _setjmp((place), NULL)
#endif

/* ── files: always bytes, never open in a program that is started ── */

#define O_NOFOLLOW 0        /* the places these files are in are the program's own folders */
#define O_NONBLOCK 0
#define O_CLOEXEC _O_NOINHERIT

static inline int pl_open(const char *name, int flags, int mode) {
    return _open(name, flags | _O_BINARY | _O_NOINHERIT, mode & (_S_IREAD | _S_IWRITE));
}

#define mkdir(name, mode) _mkdir(name)

#ifndef PATH_MAX
#define PATH_MAX 260
#endif

/* The real name of a file or folder, with links followed and "/" between folders. NULL for a device ("con", "aux"),
 * for a stream inside a file ("page.html::$DATA") and for what isn't there. */
static inline char *pl_win_realpath(const char *name, char *out) {
    HANDLE h = CreateFileA(name, 0, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL, OPEN_EXISTING,
                           FILE_FLAG_BACKUP_SEMANTICS, NULL);
    if (h == INVALID_HANDLE_VALUE) return NULL;
    char full[PATH_MAX + 8];
    DWORD n = GetFileType(h) == FILE_TYPE_DISK ? GetFinalPathNameByHandleA(h, full, sizeof full, FILE_NAME_NORMALIZED) : 0;
    CloseHandle(h);
    if (!n || n >= sizeof full) return NULL;
    const char *from = full;
    if (!strncmp(from, "\\\\?\\UNC\\", 8)) {
        from += 6;                                      /* \\?\UNC\server\... is \\server\... */
        full[6] = '\\';
    } else if (!strncmp(from, "\\\\?\\", 4)) from += 4;
    if (strlen(from) >= PATH_MAX || (strlen(from) > 2 && strchr(from + 2, ':'))) return NULL;
    size_t i = 0;
    for (; from[i]; i++) out[i] = from[i] == '\\' ? '/' : from[i];
    out[i] = 0;
    return out;
}
#define realpath(name, out) pl_win_realpath((name), (out))

#define flockfile(f) _lock_file(f)
#define funlockfile(f) _unlock_file(f)

/* ── time, text and waiting ── */

#define gmtime_r(when, out) (gmtime_s((out), (when)) ? NULL : (out))
#define localtime_r(when, out) (localtime_s((out), (when)) ? NULL : (out))

static inline char *pl_win_strndup(const char *s, size_t n) {
    size_t have = strnlen(s, n);
    char *copy = malloc(have + 1);
    if (!copy) return NULL;
    memcpy(copy, s, have);
    copy[have] = 0;
    return copy;
}
#define strndup pl_win_strndup

#define poll(fds, n, ms) WSAPoll((fds), (ULONG)(n), (ms))

/* ── libraries the computer may have ── */

#define RTLD_NOW 0
#define RTLD_LOCAL 0

/* The name is a bare "something.dll": next to the program, in Windows itself, or in a folder of PATH; never in the
 * folder the program happens to be started from. */
static inline void *dlopen(const char *name, int flags) {
    (void)flags;
    HMODULE h = LoadLibraryExA(name, NULL, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
    if (h) return (void *)h;
    char found[MAX_PATH];
    const char *path = getenv("PATH");
    DWORD n = path ? SearchPathA(path, name, NULL, sizeof found, found, NULL) : 0;
    if (!n || n >= sizeof found) return NULL;
    return (void *)LoadLibraryExA(found, NULL, LOAD_LIBRARY_SEARCH_DEFAULT_DIRS | LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR);
}
static inline void *dlsym(void *h, const char *name) { return (void *)GetProcAddress((HMODULE)h, name); }
static inline int dlclose(void *h) { return FreeLibrary((HMODULE)h) ? 0 : -1; }

/* ── starting a program ── */

/* Start a program without a shell and wait for it. The first name is looked for in PATH. Its input, output and messages
 * are the given files (0: nothing there). The exit code, or -1 when it didn't start or took longer than that. */
static inline int pl_win_run(const char *const *words, HANDLE in, HANDLE out, HANDLE err, DWORD milliseconds) {
    size_t room = 1;
    for (int i = 0; words[i]; i++) room += 2 * strlen(words[i]) + 3;
    char *line = malloc(room), *to = line;
    if (!line) return -1;
    for (int i = 0; words[i]; i++) {            /* quoted the way a C program takes its line apart */
        if (i) *to++ = ' ';
        *to++ = '"';
        size_t slashes = 0;
        for (const char *p = words[i]; ; p++) {
            if (*p == '\\') slashes++;
            else {
                if (!*p || *p == '"') while (slashes) *to++ = '\\', slashes--;
                slashes = 0;
                if (!*p) break;
                if (*p == '"') *to++ = '\\';
            }
            *to++ = *p;
        }
        *to++ = '"';
    }
    *to = 0;
    SECURITY_ATTRIBUTES inherited = {sizeof inherited, NULL, TRUE};
    HANDLE none = CreateFileA("NUL", GENERIC_READ | GENERIC_WRITE, FILE_SHARE_READ | FILE_SHARE_WRITE, &inherited,
                              OPEN_EXISTING, 0, NULL);
    HANDLE given[3] = {in ? in : none, out ? out : none, err ? err : none}, passed[3];
    int ready = none != INVALID_HANDLE_VALUE, count = 0;
    for (int i = 0; ready && i < 3; i++) {
        ready = DuplicateHandle(GetCurrentProcess(), given[i], GetCurrentProcess(), &passed[i], 0, TRUE, DUPLICATE_SAME_ACCESS);
        if (ready) count++;
    }
    int code = -1;
    SIZE_T size = 0;
    InitializeProcThreadAttributeList(NULL, 1, 0, &size);
    LPPROC_THREAD_ATTRIBUTE_LIST only = malloc(size);
    if (ready && only && InitializeProcThreadAttributeList(only, 1, 0, &size)) {
        STARTUPINFOEXA start = {0};             /* it gets these three files and no other file or connection of ours */
        PROCESS_INFORMATION process;
        start.StartupInfo.cb = sizeof start;
        start.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
        start.StartupInfo.hStdInput = passed[0];
        start.StartupInfo.hStdOutput = passed[1];
        start.StartupInfo.hStdError = passed[2];
        start.lpAttributeList = only;
        if (UpdateProcThreadAttribute(only, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST, passed, sizeof passed, NULL, NULL) &&
            CreateProcessA(NULL, line, NULL, NULL, TRUE, EXTENDED_STARTUPINFO_PRESENT | CREATE_NO_WINDOW, NULL, NULL,
                           &start.StartupInfo, &process)) {
            DWORD left = 0;
            if (WaitForSingleObject(process.hProcess, milliseconds) == WAIT_OBJECT_0) {
                if (GetExitCodeProcess(process.hProcess, &left)) code = (int)left;
            } else {
                TerminateProcess(process.hProcess, 1);
                WaitForSingleObject(process.hProcess, INFINITE);
            }
            CloseHandle(process.hThread);
            CloseHandle(process.hProcess);
        }
        DeleteProcThreadAttributeList(only);
    }
    for (int i = 0; i < count; i++) CloseHandle(passed[i]);
    if (none != INVALID_HANDLE_VALUE) CloseHandle(none);
    free(only);
    free(line);
    return code;
}

#define PL_PYTHON "python"          /* its name on Windows */

#else
#define pl_open open
#define PL_PYTHON "python3"
#endif
#endif
