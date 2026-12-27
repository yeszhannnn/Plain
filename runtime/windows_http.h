/* Requests on Windows: the few libcurl functions the runtime calls, over WinHTTP, which every Windows has.
 *
 * A handle keeps the options it was given. http:// and https:// go through WinHTTP; what only libcurl can do (sending
 * email, and signing a request to S3) is handed to a libcurl.dll if the computer has one. Included by libs.h. */
#ifndef PL_WINDOWS_HTTP_H
#define PL_WINDOWS_HTTP_H
#include <winhttp.h>
#include <stdarg.h>

#define PL_HTTP_OPTIONS 40
#define PL_HTTP_CHUNK 16384

struct curl_slist {             /* the same layout as libcurl's own */
    char *data;
    struct curl_slist *next;
};

typedef struct {
    int option, copied;
    union { long number; void *pointer; long long large; } value;
} PlHttpOption;

typedef struct {
    PlHttpOption options[PL_HTTP_OPTIONS];
    int count;
    long status;
} PlHttp;

static struct {
    int tried, there;
    CURLcode (*global_init)(long);
    CURL *(*easy_init)(void);
    CURLcode (*easy_setopt)(CURL *, int, ...);
    CURLcode (*easy_perform)(CURL *);
    CURLcode (*easy_getinfo)(CURL *, int, ...);
    void (*easy_cleanup)(CURL *);
    const char *(*easy_strerror)(CURLcode);
} pl_libcurl;

static int pl_real_curl(void) {
    static SRWLOCK lock = SRWLOCK_INIT;
    AcquireSRWLockExclusive(&lock);
    if (!pl_libcurl.tried) {
        static const char *const libraries[] = {"libcurl-x64.dll", "libcurl-arm64.dll", "libcurl.dll", "libcurl-4.dll", NULL};
        static const char *const names[] = {"curl_global_init", "curl_easy_init", "curl_easy_setopt", "curl_easy_perform",
                                            "curl_easy_getinfo", "curl_easy_cleanup", "curl_easy_strerror", NULL};
        pl_libcurl.there = pl_load_functions(libraries, names, (void **)&pl_libcurl.global_init)
            && pl_libcurl.global_init(CURL_GLOBAL_DEFAULT) == CURLE_OK;
        pl_libcurl.tried = 1;
    }
    ReleaseSRWLockExclusive(&lock);
    return pl_libcurl.there;
}

static CURLcode pl_http_global_init(long flags) { (void)flags; return CURLE_OK; }
static CURL *pl_http_init(void) { return calloc(1, sizeof(PlHttp)); }
static void pl_http_cleanup(CURL *c) {
    PlHttp *h = c;
    for (int i = 0; i < h->count; i++) if (h->options[i].copied) free(h->options[i].value.pointer);
    free(h);
}

#define PL_CURLOPT_AWS_SIGV4 10305

/* the texts libcurl makes its own copies of: the address, the proxy, the custom method, a name and a password, the sender */
static int pl_http_copies(int option) {
    return option == CURLOPT_URL || option == CURLOPT_PROXY || option == 10036 || option == 10173 || option == 10174 ||
           option == CURLOPT_MAIL_FROM || option == PL_CURLOPT_AWS_SIGV4;
}

static PlHttpOption *pl_http_option(PlHttp *h, int option) {
    for (int i = 0; i < h->count; i++) if (h->options[i].option == option) return &h->options[i];
    return NULL;
}
static void *pl_http_pointer(PlHttp *h, int option) {
    PlHttpOption *o = pl_http_option(h, option);
    return o ? o->value.pointer : NULL;
}
static long pl_http_number(PlHttp *h, int option) {
    PlHttpOption *o = pl_http_option(h, option);
    return o ? o->value.number : 0;
}

static CURLcode pl_http_setopt(CURL *c, int option, ...) {
    PlHttp *h = c;
    if (option == PL_CURLOPT_AWS_SIGV4 && !pl_real_curl()) return 4;
    PlHttpOption *o = pl_http_option(h, option);
    if (!o) {
        if (h->count == PL_HTTP_OPTIONS) return 27;
        o = &h->options[h->count++];
        o->option = option;
    }
    if (o->copied) free(o->value.pointer);
    o->copied = 0;
    va_list ap;
    va_start(ap, option);
    if (option < 10000) o->value.number = va_arg(ap, long);
    else if (option < 30000) o->value.pointer = va_arg(ap, void *);
    else o->value.large = va_arg(ap, long long);
    va_end(ap);
    if (pl_http_copies(option) && o->value.pointer) {
        o->value.pointer = _strdup(o->value.pointer);
        if (!o->value.pointer) return 27;
        o->copied = 1;
    }
    return CURLE_OK;
}

static CURLcode pl_http_getinfo(CURL *c, int info, ...) {
    va_list ap;
    va_start(ap, info);
    if (info == CURLINFO_RESPONSE_CODE) *va_arg(ap, long *) = ((PlHttp *)c)->status;
    va_end(ap);
    return info == CURLINFO_RESPONSE_CODE ? CURLE_OK : 48;
}

static struct curl_slist *pl_http_append(struct curl_slist *list, const char *text) {
    struct curl_slist *one = malloc(sizeof *one);
    char *copy = one ? _strdup(text) : NULL;
    if (!copy) { free(one); return NULL; }
    *one = (struct curl_slist){copy, NULL};
    if (!list) return one;
    struct curl_slist *last = list;
    while (last->next) last = last->next;
    last->next = one;
    return list;
}
static void pl_http_free_list(struct curl_slist *list) {
    while (list) {
        struct curl_slist *next = list->next;
        free(list->data);
        free(list);
        list = next;
    }
}

static const char *pl_http_error(CURLcode code) {
    switch (code) {
    case CURLE_OK: return "No error";
    case 3: return "The address is not right";
    case 4: return "On Windows this needs libcurl: put libcurl-x64.dll (from curl.se) next to the program";
    case 6: return "Could not resolve host name";
    case 7: return "Could not connect to server";
    case 23: return "The answer is too large";
    case 28: return "Timeout was reached";
    case 42: return "Operation was cancelled";
    case 56: return "The connection broke";
    case 60: return "The server's certificate is not trusted";
    default: return pl_libcurl.there ? pl_libcurl.easy_strerror(code) : "The request failed";
    }
}

/* one request by libcurl itself, with the same options */
static CURLcode pl_http_by_libcurl(PlHttp *h) {
    if (!pl_real_curl()) return 4;
    CURL *c = pl_libcurl.easy_init();
    if (!c) return 27;
    CURLcode rc = CURLE_OK;
    for (int i = 0; i < h->count && rc == CURLE_OK; i++) {
        PlHttpOption *o = &h->options[i];
        rc = o->option < 10000 ? pl_libcurl.easy_setopt(c, o->option, o->value.number) :
             o->option < 30000 ? pl_libcurl.easy_setopt(c, o->option, o->value.pointer) :
                                 pl_libcurl.easy_setopt(c, o->option, o->value.large);
    }
    /* the certificates Windows trusts, whichever TLS library this libcurl has (CURLOPT_SSL_OPTIONS, NATIVE_CA) */
    if (rc == CURLE_OK) pl_libcurl.easy_setopt(c, 216, 16L);
    if (rc == CURLE_OK) rc = pl_libcurl.easy_perform(c);
    pl_libcurl.easy_getinfo(c, CURLINFO_RESPONSE_CODE, &h->status);
    pl_libcurl.easy_cleanup(c);
    return rc;
}

/* ── WinHTTP. It calls back on threads of its own, which touch nothing but this record. ── */

typedef struct {
    HANDLE done, closed;
    DWORD result, error, length;
    char chunk[PL_HTTP_CHUNK];
} PlHttpCall;

static void CALLBACK pl_http_step(HINTERNET handle, DWORD_PTR context, DWORD what, void *info, DWORD length) {
    PlHttpCall *call = (PlHttpCall *)context;
    (void)handle;
    if (!call) return;
    switch (what) {
    case WINHTTP_CALLBACK_STATUS_REQUEST_ERROR:
        call->error = ((WINHTTP_ASYNC_RESULT *)info)->dwError;
        break;
    case WINHTTP_CALLBACK_STATUS_READ_COMPLETE:
        call->length = length;
        break;
    case WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE:
    case WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE:
        break;
    case WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING:
        SetEvent(call->closed);
        return;
    default:
        return;
    }
    SetEvent(call->done);
}

static CURLcode pl_http_code(DWORD error) {
    switch (error) {
    case 0: return CURLE_OK;
    case ERROR_WINHTTP_TIMEOUT: return 28;
    case ERROR_WINHTTP_NAME_NOT_RESOLVED: return 6;
    case ERROR_WINHTTP_CANNOT_CONNECT: return 7;
    case ERROR_WINHTTP_SECURE_FAILURE: return 60;
    case ERROR_WINHTTP_INVALID_URL: case ERROR_WINHTTP_UNRECOGNIZED_SCHEME: return 3;
    case ERROR_WINHTTP_REDIRECT_FAILED: return 47;
    default: return 56;
    }
}

typedef int (*PlHttpProgress)(void *, long long, long long, long long, long long);

/* wait for the step that was started: its error, 28 when time is up, or 42 when the work was cancelled */
static CURLcode pl_http_wait(PlHttp *h, PlHttpCall *call, BOOL started, ULONGLONG deadline) {
    if (!started) return pl_http_code(GetLastError());
    PlHttpProgress progress = (PlHttpProgress)pl_http_pointer(h, CURLOPT_XFERINFOFUNCTION);
    PlHttpOption *off = pl_http_option(h, CURLOPT_NOPROGRESS);
    if (!off || off->value.number) progress = NULL;
    while (WaitForSingleObject(call->done, 50) == WAIT_TIMEOUT) {
        if (progress && progress(NULL, 0, 0, 0, 0)) return 42;
        if (GetTickCount64() >= deadline) return 28;
    }
    return pl_http_code(call->error);
}

/* UTF-8, or the bytes as they are when it isn't; made with malloc */
static WCHAR *pl_http_wide(const char *text, size_t n) {
    int length = n ? MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text, (int)n, NULL, 0) : 0;
    WCHAR *out = malloc(((length > 0 ? (size_t)length : n) + 1) * sizeof *out);
    if (!out) return NULL;
    if (length > 0) MultiByteToWideChar(CP_UTF8, 0, text, (int)n, out, length);
    else {
        for (size_t i = 0; i < n; i++) out[i] = (unsigned char)text[i];
        length = (int)n;
    }
    out[length] = 0;
    return out;
}

static int pl_http_header(HINTERNET request, const char *line) {
    WCHAR *wide = pl_http_wide(line, strlen(line));
    if (!wide) return 0;
    BOOL ok = WinHttpAddRequestHeaders(request, wide, (DWORD)-1, WINHTTP_ADDREQ_FLAG_ADD | WINHTTP_ADDREQ_FLAG_REPLACE);
    free(wide);
    return ok;
}

/* "name:password@" of an address, as the header that says who asks */
static int pl_http_basic(HINTERNET request, const char *who, size_t n) {
    static const char digits[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    char *plain = malloc(n + 1), *line = malloc(4 * (n / 3 + 1) + 32);
    int ok = plain && line;
    if (ok) {
        size_t m = 0, at = (size_t)sprintf(line, "Authorization: Basic ");
        for (size_t i = 0; i < n; i++) {
            unsigned byte;
            if (who[i] == '%' && i + 2 < n && sscanf(who + i + 1, "%2x", &byte) == 1) plain[m++] = (char)byte, i += 2;
            else plain[m++] = who[i];
        }
        for (size_t i = 0; i < m; i += 3) {
            unsigned a = (unsigned char)plain[i], b = i + 1 < m ? (unsigned char)plain[i + 1] : 0;
            unsigned c = i + 2 < m ? (unsigned char)plain[i + 2] : 0;
            line[at++] = digits[a >> 2];
            line[at++] = digits[(a & 3) << 4 | b >> 4];
            line[at++] = i + 1 < m ? digits[(b & 15) << 2 | c >> 6] : '=';
            line[at++] = i + 2 < m ? digits[c & 63] : '=';
        }
        line[at] = 0;
        ok = pl_http_header(request, line);
    }
    free(plain);
    free(line);
    return ok;
}

static CURLcode pl_http_perform(CURL *handle) {
    PlHttp *h = handle;
    h->status = 0;
    const char *url = pl_http_pointer(h, CURLOPT_URL);
    if (!url) return 3;
    if (!_strnicmp(url, "smtp", 4) || pl_http_option(h, PL_CURLOPT_AWS_SIGV4)) return pl_http_by_libcurl(h);
    int secure = !_strnicmp(url, "https://", 8);
    const char *at = secure ? url + 8 : !_strnicmp(url, "http://", 7) ? url + 7 : strstr(url, "://") ? NULL : url;
    if (!at) return 1;
    size_t place = strcspn(at, "/?#"), who = 0;
    for (size_t i = 0; i < place; i++) if (at[i] == '@') who = i + 1;
    const char *host = at + who, *rest = at + place;
    size_t host_length = place - who;
    unsigned long port = secure ? 443 : 80;
    const char *colon = memchr(host, ']', host_length);         /* [::1]:8080 */
    colon = memchr(colon ? colon : host, ':', host_length - (size_t)((colon ? colon : host) - host));
    if (colon) {
        char *end;
        port = strtoul(colon + 1, &end, 10);
        if (end != host + host_length || end == colon + 1 || !port || port > 65535) return 3;
        host_length = (size_t)(colon - host);
    }
    if (!host_length) return 3;
    for (const char *p = url; *p; p++) if ((unsigned char)*p <= ' ') return 3;
    size_t rest_length = strcspn(rest, "#");

    long seconds = pl_http_number(h, CURLOPT_TIMEOUT);
    ULONGLONG deadline = seconds > 0 ? GetTickCount64() + (ULONGLONG)seconds * 1000 : ~0ull;
    const char *proxy = pl_http_pointer(h, CURLOPT_PROXY);
    CURLcode rc = 27;
    HINTERNET session = NULL, connection = NULL, request = NULL;
    WCHAR *wide_host = pl_http_wide(host, host_length), *wide_rest = NULL;
    char *path = malloc(rest_length + 2);
    PlHttpCall *call = calloc(1, sizeof *call);
    if (path) {
        int bare = !rest_length || *rest != '/';                /* "http://host?x=1" asks for "/?x=1" */
        path[0] = '/';
        memcpy(path + bare, rest, rest_length);
        path[rest_length + (size_t)bare] = 0;
        wide_rest = pl_http_wide(path, strlen(path));
    }
    if (!wide_host || !wide_rest || !call) goto end;
    call->done = CreateEventW(NULL, FALSE, FALSE, NULL);
    call->closed = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!call->done || !call->closed) goto end;
    rc = 7;
    session = WinHttpOpen(NULL, proxy && !*proxy ? WINHTTP_ACCESS_TYPE_NO_PROXY : WINHTTP_ACCESS_TYPE_AUTOMATIC_PROXY,
                          WINHTTP_NO_PROXY_NAME, WINHTTP_NO_PROXY_BYPASS, WINHTTP_FLAG_ASYNC);
    if (!session) session = WinHttpOpen(NULL, WINHTTP_ACCESS_TYPE_NO_PROXY, WINHTTP_NO_PROXY_NAME,
                                        WINHTTP_NO_PROXY_BYPASS, WINHTTP_FLAG_ASYNC);
    if (!session) goto end;
    int limit = seconds > 0 && seconds < 2000000 ? (int)seconds * 1000 : 0;
    WinHttpSetTimeouts(session, limit, limit ? limit : 60000, limit, limit);
    connection = WinHttpConnect(session, wide_host, (INTERNET_PORT)port, 0);
    if (!connection) goto end;
    const char *body = pl_http_pointer(h, CURLOPT_POSTFIELDS);
    PlHttpOption *size = pl_http_option(h, CURLOPT_POSTFIELDSIZE);
    DWORD body_length = !body ? 0 : size && size->value.number >= 0 ? (DWORD)size->value.number : (DWORD)strlen(body);
    request = WinHttpOpenRequest(connection, body ? L"POST" : L"GET", wide_rest, NULL, WINHTTP_NO_REFERER,
                                 WINHTTP_DEFAULT_ACCEPT_TYPES, secure ? WINHTTP_FLAG_SECURE : 0);
    if (!request) goto end;
    DWORD_PTR context = (DWORD_PTR)call;
    DWORD off = WINHTTP_DISABLE_COOKIES | WINHTTP_DISABLE_AUTHENTICATION;
    DWORD follow = pl_http_number(h, CURLOPT_FOLLOWLOCATION) ? WINHTTP_OPTION_REDIRECT_POLICY_ALWAYS
                                                             : WINHTTP_OPTION_REDIRECT_POLICY_NEVER;
    if (!WinHttpSetOption(request, WINHTTP_OPTION_CONTEXT_VALUE, &context, sizeof context) ||
        WinHttpSetStatusCallback(request, pl_http_step, WINHTTP_CALLBACK_FLAG_ALL_COMPLETIONS | WINHTTP_CALLBACK_FLAG_HANDLES,
                                 0) == WINHTTP_INVALID_STATUS_CALLBACK) {
        WinHttpCloseHandle(request);
        request = NULL;
        goto end;
    }
    WinHttpSetOption(request, WINHTTP_OPTION_DISABLE_FEATURE, &off, sizeof off);
    if (!WinHttpSetOption(request, WINHTTP_OPTION_REDIRECT_POLICY, &follow, sizeof follow)) goto end;
    int asks = 0;
    for (struct curl_slist *l = pl_http_pointer(h, CURLOPT_HTTPHEADER); l; l = l->next) {
        if (!_strnicmp(l->data, "Accept:", 7)) asks = 1;
        if (!pl_http_header(request, l->data)) goto end;
    }
    if (!asks && !pl_http_header(request, "Accept: */*")) goto end;
    if (who > 1 && !pl_http_basic(request, at, who - 1)) goto end;
    rc = pl_http_wait(h, call, WinHttpSendRequest(request, WINHTTP_NO_ADDITIONAL_HEADERS, 0, (void *)body, body_length,
                                                  body_length, context), deadline);
    if (rc != CURLE_OK) goto end;
    rc = pl_http_wait(h, call, WinHttpReceiveResponse(request, NULL), deadline);
    if (rc != CURLE_OK) goto end;
    DWORD status = 0, status_size = sizeof status;
    if (!WinHttpQueryHeaders(request, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, WINHTTP_HEADER_NAME_BY_INDEX,
                             &status, &status_size, WINHTTP_NO_HEADER_INDEX)) { rc = 56; goto end; }
    h->status = (long)status;
    size_t (*take)(char *, size_t, size_t, void *) =
        (size_t (*)(char *, size_t, size_t, void *))pl_http_pointer(h, CURLOPT_WRITEFUNCTION);
    void *to = pl_http_pointer(h, CURLOPT_WRITEDATA);
    for (;;) {
        call->length = 0;
        rc = pl_http_wait(h, call, WinHttpReadData(request, call->chunk, sizeof call->chunk, NULL), deadline);
        if (rc != CURLE_OK || !call->length) break;
        if (take && take(call->chunk, 1, call->length, to) != call->length) { rc = 23; break; }
    }
end:
    if (request) {
        WinHttpCloseHandle(request);
        WaitForSingleObject(call->closed, INFINITE);    /* after it no callback uses the record */
    }
    if (connection) WinHttpCloseHandle(connection);
    if (session) WinHttpCloseHandle(session);
    if (call) {
        if (call->done) CloseHandle(call->done);
        if (call->closed) CloseHandle(call->closed);
    }
    free(call);
    free(path);
    free(wide_host);
    free(wide_rest);
    return rc;
}

#endif
