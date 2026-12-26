/* Signing in with Google, GitHub or another OpenID Connect provider: the authorization code flow with PKCE.
 * plainc/signin.py does the same in the interpreter. The rules around it, with the accounts, are Plain sentences in
 * account_providers.eng. The ID token comes straight from the provider over HTTPS, so the connection vouches for it
 * (OpenID Connect Core, 3.1.3.7) and its claims are checked here. Included by net.c. */
#include "json.h"
#include <stdarg.h>

void pl_sha256(const void *data, size_t n, unsigned char out[32]);
char *pl_trim(const char *s);

enum { SIGN_IN_LIMIT = 256 * 1024 };

typedef struct {
    const char *name, *issuer, *back;
    char slug[64];
    J *kept[8];              /* the answers read so far: put away when the step ends */
    int answers;
    char why[160];           /* what stopped it: goes to the program's log, never to the visitor */
} SignIn;

static char *refuse(SignIn *s, const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(s->why, sizeof s->why, fmt, ap);
    va_end(ap);
    return NULL;
}

static J *keep_answer(SignIn *s, J *answer) { return s->kept[s->answers++] = answer; }

static void url_quoted(Buf *b, const char *s) {
    for (; *s; s++) {
        unsigned char c = (unsigned char)*s;
        if (letter_or_digit(c) || strchr("-._~", c)) buf_putc(b, (char)c);
        else {
            static const char hex[] = "0123456789ABCDEF";
            buf_putc(b, '%');
            buf_putc(b, hex[c >> 4]);
            buf_putc(b, hex[c & 15]);
        }
    }
}

static void pair_of(Buf *b, const char *key, const char *value) {
    if (b->n && b->p[b->n - 1] != '?') buf_putc(b, '&');
    buf_puts(b, key);
    buf_putc(b, '=');
    url_quoted(b, value);
}

static int visible(const char *s, size_t most) {
    size_t n = 0;
    for (; s[n]; n++) if ((unsigned char)s[n] < 33 || (unsigned char)s[n] > 126) return 0;
    return n && n <= most;
}

/* HTTPS, or a server on this computer while developing. */
static int safe_address(const char *url) {
    int https = !strncmp(url, "https://", 8);
    if (!visible(url, 4096) || (!https && strncmp(url, "http://", 7))) return 0;
    const char *host = url + (https ? 8 : 7);
    size_t n = 0;
    while (letter_or_digit((unsigned char)host[n]) || host[n] == '.' || host[n] == '-') n++;
    if (!n || (!https && !(n == 9 && (!strncmp(host, "localhost", 9) || !strncmp(host, "127.0.0.1", 9))))) return 0;
    if (host[n] == ':') {
        size_t digits = strspn(host + ++n, "0123456789");
        if (!digits || digits > 5) return 0;
        n += digits;
    }
    return !host[n] || host[n] == '/';
}

static const char *sign_in_setting(SignIn *s, const char *what) {
    char key[96];
    size_t n = 0;
    for (const char *p = s->slug; *p; p++) key[n++] = *p == '-' ? '_' : *p >= 'a' && *p <= 'z' ? *p - 32 : *p;
    snprintf(key + n, sizeof key - n, "_%s", what);
    const char *value = getenv(key);
    return value && visible(value, 2048) ? value : refuse(s, "set %s in the environment", key);
}

typedef struct { Buf body; int too_long; } ProviderReply;

static size_t on_provider_data(char *p, size_t size, size_t n, void *to) {
    ProviderReply *r = to;
    if (r->body.n + size * n > SIGN_IN_LIMIT) {
        r->too_long = 1;
        return 0;
    }
    buf_put(&r->body, p, size * n);
    return size * n;
}

/* The provider's answer, or NULL. form: what is posted, or NULL. No redirects: an answer comes from the address asked. */
static J *provider_json(SignIn *s, const char *url, const Buf *form, const char *authorization) {
    if (!safe_address(url)) return (J *)refuse(s, "the provider gave an address without HTTPS");
    pthread_once(&curl_once, net_start);
    CURL *c = have_curl ? curl_easy_init() : NULL;
    if (!c) return (J *)refuse(s, "the program can't send requests (is libcurl installed?)");
    ProviderReply reply = {{0}, 0};
    struct curl_slist *h = curl_slist_append(NULL, "Accept: application/json");
    h = curl_slist_append(h, "User-Agent: Plain");
    if (form) h = curl_slist_append(h, "Content-Type: application/x-www-form-urlencoded");
    if (authorization) {
        Buf line = {0};
        buf_puts(&line, "Authorization: ");
        buf_puts(&line, authorization);
        h = curl_slist_append(h, line.p);
    }
    curl_easy_setopt(c, CURLOPT_URL, url);
    curl_easy_setopt(c, CURLOPT_FOLLOWLOCATION, 0L);
    curl_easy_setopt(c, CURLOPT_WRITEFUNCTION, on_provider_data);
    curl_easy_setopt(c, CURLOPT_WRITEDATA, &reply);
    curl_easy_setopt(c, CURLOPT_TIMEOUT, 10L);
    curl_easy_setopt(c, CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(c, CURLOPT_HTTPHEADER, h);
    if (form) {
        curl_easy_setopt(c, CURLOPT_POSTFIELDS, form->p);
        curl_easy_setopt(c, CURLOPT_POSTFIELDSIZE, (long)form->n);
    }
    long status = 0;
    CURLcode rc = curl_easy_perform(c);
    curl_easy_getinfo(c, CURLINFO_RESPONSE_CODE, &status);
    curl_easy_cleanup(c);
    curl_slist_free_all(h);
    if (rc != CURLE_OK) return (J *)refuse(s, reply.too_long ? "the provider's answer is not right" : "the provider can't be reached");
    if (status != 200) return (J *)refuse(s, "the provider answered with status %ld", status);
    J *found = reply.body.p ? jparse(reply.body.p) : NULL;
    return found ? keep_answer(s, found) : (J *)refuse(s, "the provider's answer is not JSON");
}

static const char *text_in(SignIn *s, J *o, const char *key) {
    J *v = jget(o, key);
    return v && v->type == J_STR && *v->s ? v->s : refuse(s, "the provider's answer has no \"%s\"", key);
}

static int is_github(const SignIn *s) { return !strcmp(s->slug, "github"); }

static char *under(const char *base, const char *path) {
    Buf b = {0};
    size_t n = strlen(base);
    while (n && base[n - 1] == '/') n--;
    buf_put(&b, base, n);
    buf_puts(&b, path);
    return buf_take(&b);
}

static J *configuration(SignIn *s) {
    J *found = provider_json(s, under(s->issuer, "/.well-known/openid-configuration"), NULL, NULL);
    const char *issuer = found ? text_in(s, found, "issuer") : NULL;
    if (!issuer) return NULL;
    return strcmp(issuer, s->issuer) ? (J *)refuse(s, "the provider's configuration is for another issuer") : found;
}

static void url_base64(Buf *b, const unsigned char *bytes, size_t n) {
    size_t from = b->n;
    base64(b, bytes, n);
    while (b->n > from && b->p[b->n - 1] == '=') b->p[--b->n] = 0;
    for (size_t i = from; i < b->n; i++) b->p[i] = b->p[i] == '+' ? '-' : b->p[i] == '/' ? '_' : b->p[i];
}

/* Where the visitor's browser goes to sign in. */
static char *sign_in_address(SignIn *s, const char *state, const char *nonce, const char *verifier) {
    const char *client = sign_in_setting(s, "CLIENT_ID"), *where;
    if (!client || !sign_in_setting(s, "CLIENT_SECRET")) return NULL;
    if (is_github(s)) where = under(s->issuer, "/login/oauth/authorize");
    else {
        J *found = configuration(s);
        where = found ? text_in(s, found, "authorization_endpoint") : NULL;
        if (!where) return NULL;
    }
    if (!safe_address(where)) return refuse(s, "the provider gave an address without HTTPS");
    unsigned char digest[32];
    pl_sha256(verifier, strlen(verifier), digest);
    Buf challenge = {0}, b = {0};
    url_base64(&challenge, digest, sizeof digest);
    buf_puts(&b, where);
    if (!strchr(where, '?')) buf_putc(&b, '?');
    pair_of(&b, "response_type", "code");
    pair_of(&b, "client_id", client);
    pair_of(&b, "redirect_uri", s->back);
    pair_of(&b, "scope", is_github(s) ? "read:user user:email" : "openid email");
    pair_of(&b, "state", state);
    if (!is_github(s)) pair_of(&b, "nonce", nonce);
    pair_of(&b, "code_challenge", challenge.p);
    pair_of(&b, "code_challenge_method", "S256");
    return buf_take(&b);
}

/* What the ID token says: its middle part. */
static J *claims_of(SignIn *s, const char *token) {
    const char *from = strchr(token, '.'), *to = from ? strchr(from + 1, '.') : NULL;
    Buf b = {0};
    if (!to || strchr(to + 1, '.')) return (J *)refuse(s, "the ID token is not right");
    unsigned bits = 0;
    int have = 0;
    for (const char *p = from + 1; p < to; p++) {
        int v = *p >= 'A' && *p <= 'Z' ? *p - 'A' : *p >= 'a' && *p <= 'z' ? *p - 'a' + 26 :
                *p >= '0' && *p <= '9' ? *p - '0' + 52 : *p == '-' ? 62 : *p == '_' ? 63 : -1;
        if (v < 0) return (J *)refuse(s, "the ID token is not right");
        bits = bits << 6 | (unsigned)v;
        have += 6;
        if (have >= 8) {
            have -= 8;
            buf_putc(&b, (char)(bits >> have & 255));
        }
    }
    J *found = b.p && strlen(b.p) == b.n ? jparse(b.p) : NULL;
    if (found) keep_answer(s, found);
    return found && found->type == J_OBJ ? found : (J *)refuse(s, "the ID token is not right");
}

static const char *confirmed(J *claims) {
    J *email = jget(claims, "email"), *sure = jget(claims, "email_verified");
    int yes = sure && ((sure->type == J_BOOL && sure->i) || (sure->type == J_STR && !strcmp(sure->s, "true")));
    return yes && email && email->type == J_STR ? email->s : "";
}

static int has_text(J *list, const char *s) {
    if (!list || list->type != J_ARR) return 0;
    for (int i = 0; i < list->len; i++)
        if (list->items[i]->type == J_STR && !strcmp(list->items[i]->s, s)) return 1;
    return 0;
}

static char *bearer(const char *token) {
    Buf b = {0};
    buf_puts(&b, "Bearer ");
    buf_puts(&b, token);
    return buf_take(&b);
}

static const char *github_person(SignIn *s, Buf *form, const char **email) {
    static const char github[] = "https://github.com";
    int own = strcmp(under(s->issuer, ""), github) != 0;
    J *reply = provider_json(s, under(s->issuer, "/login/oauth/access_token"), form, NULL);
    const char *access = reply ? text_in(s, reply, "access_token") : NULL;
    if (!access) return NULL;
    if (!visible(access, 4096)) return refuse(s, "the provider's answer is not right");
    J *user = provider_json(s, own ? under(s->issuer, "/api/v3/user") : "https://api.github.com/user", NULL, bearer(access));
    J *id = user ? jget(user, "id") : NULL;
    if (!user) return NULL;
    if (!id || id->type != J_NUM || id->is_float || id->i <= 0) return refuse(s, "the provider's answer has no \"id\"");
    J *emails = provider_json(s, own ? under(s->issuer, "/api/v3/user/emails") : "https://api.github.com/user/emails",
                              NULL, bearer(access));
    if (!emails) return NULL;
    for (int i = 0; emails->type == J_ARR && i < emails->len; i++) {
        J *main = jget(emails->items[i], "primary"), *sure = jget(emails->items[i], "verified"),
          *address = jget(emails->items[i], "email");
        if (main && main->type == J_BOOL && main->i && sure && sure->type == J_BOOL && sure->i &&
            address && address->type == J_STR) {
            *email = address->s;
            break;
        }
    }
    char number[24];
    snprintf(number, sizeof number, "%lld", id->i);
    return pl_strdup(number);
}

static const char *openid_person(SignIn *s, Buf *form, const char *client, const char *secret, const char *nonce,
                                 const char **email) {
    J *found = configuration(s);
    const char *where = found ? text_in(s, found, "token_endpoint") : NULL;
    if (!where) return NULL;
    char *authorization = NULL;
    if (has_text(jget(found, "token_endpoint_auth_methods_supported"), "client_secret_post")) {
        pair_of(form, "client_id", client);
        pair_of(form, "client_secret", secret);
    } else {
        Buf pair = {0}, b = {0};
        url_quoted(&pair, client);
        buf_putc(&pair, ':');
        url_quoted(&pair, secret);
        buf_puts(&b, "Basic ");
        base64(&b, (const unsigned char *)pair.p, pair.n);
        authorization = buf_take(&b);
    }
    J *reply = provider_json(s, where, form, authorization);
    const char *token = reply ? text_in(s, reply, "id_token") : NULL;
    J *claims = token ? claims_of(s, token) : NULL;
    if (!claims) return NULL;
    const char *issuer = text_in(s, claims, "iss"), *echoed = text_in(s, claims, "nonce"), *subject = text_in(s, claims, "sub");
    if (!issuer || !echoed || !subject) return NULL;
    J *aud = jget(claims, "aud"), *azp = jget(claims, "azp"), *ends = jget(claims, "exp");
    int ours = aud && aud->type == J_STR ? !strcmp(aud->s, client) : has_text(aud, client);
    if (ours && aud->type == J_ARR && aud->len > 1) ours = azp && azp->type == J_STR && !strcmp(azp->s, client);
    double until = ends && ends->type == J_NUM ? (ends->is_float ? ends->d : (double)ends->i) : 0;
    if (strcmp(issuer, s->issuer) || !ours || until < (double)time(NULL) - 60 || strcmp(echoed, nonce))
        return refuse(s, "the ID token is for something else");
    *email = confirmed(claims);
    J *more = jget(found, "userinfo_endpoint");
    if (!**email && more && more->type == J_STR) {
        const char *access = text_in(s, reply, "access_token");
        if (!access) return NULL;
        if (!visible(access, 16384)) return refuse(s, "the provider's answer is not right");
        J *user = provider_json(s, more->s, NULL, bearer(access));
        const char *same = user ? text_in(s, user, "sub") : NULL;
        if (!same) return NULL;
        if (strcmp(same, subject)) return refuse(s, "the provider's answer is about someone else");
        *email = confirmed(user);
    }
    return subject;
}

/* An email as the accounts keep it: trimmed, in lowercase; "" when it is not one. */
static char *plain_email(const char *s) {
    char *p = pl_lower(pl_trim(s));
    char *at = strchr(p, '@');
    size_t n = strlen(p);
    if (!at || at == p || n > 254 || strchr(at + 1, '@')) return "";
    for (size_t i = 0; i < n; i++) if ((unsigned char)p[i] <= 32 || p[i] == 127) return "";
    char *dot = strrchr(at, '.');
    return dot && dot > at + 1 && dot[1] ? p : "";
}

/* Who signed in: " provider:their id at the provider " and their confirmed email ("" without one). */
static char *sign_in_person(SignIn *s, const char *code, const char *nonce, const char *verifier) {
    const char *client = sign_in_setting(s, "CLIENT_ID"), *secret = sign_in_setting(s, "CLIENT_SECRET"), *email = "";
    if (!client || !secret) return NULL;
    if (!visible(code, 2048)) return refuse(s, "the provider sent no usable code");
    Buf form = {0}, b = {0};
    pair_of(&form, "grant_type", "authorization_code");
    pair_of(&form, "code", code);
    pair_of(&form, "redirect_uri", s->back);
    pair_of(&form, "code_verifier", verifier);
    if (is_github(s)) {
        pair_of(&form, "client_id", client);
        pair_of(&form, "client_secret", secret);
    }
    const char *subject = is_github(s) ? github_person(s, &form, &email) : openid_person(s, &form, client, secret, nonce, &email);
    if (!subject) return NULL;
    if (strlen(subject) > 255) return refuse(s, "the ID at the provider is too long");
    buf_putc(&b, ' ');
    buf_puts(&b, s->slug);
    buf_putc(&b, ':');
    url_quoted(&b, subject);
    buf_puts(&b, " \n");
    buf_puts(&b, plain_email(email));
    return buf_take(&b);
}

/* The two built-in steps: "" when the sign-in can't go on. values: name, issuer, the address back and three texts. */
static char *sign_in_step(List *values, int step) {
    const char *v[6];
    for (int i = 0; i < 6; i++) v[i] = i < values->len ? nz((const char *)(intptr_t)values->items[i]) : "";
    SignIn s = {.name = v[0], .issuer = v[1], .back = v[2]};
    size_t n = 0;
    for (const char *p = s.name; *p && n + 1 < sizeof s.slug; p++) {
        char c = *p >= 'A' && *p <= 'Z' ? *p + 32 : *p;
        if ((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')) s.slug[n++] = c;
        else if (n && s.slug[n - 1] != '-') s.slug[n++] = '-';
    }
    while (n && s.slug[n - 1] == '-') n--;
    s.slug[n] = 0;
    char *answer = step ? sign_in_person(&s, v[3], v[4], v[5]) : sign_in_address(&s, v[3], v[4], v[5]);
    while (s.answers) jfree(s.kept[--s.answers]);
    if (answer) return answer;
    fprintf(stderr, "Signing in with %s stopped: %s.\n", s.name, s.why);
    return "";
}

char *pl_signin_address(List *values) { return sign_in_step(values, 0); }
char *pl_signin_person(List *values) { return sign_in_step(values, 1); }
