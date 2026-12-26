/* Two-step sign-in (runtime/account_two_step.eng): the codes an app on the phone shows (TOTP, RFC 6238: HMAC-SHA1, 30
 * seconds, 6 digits) and recovery codes, kept only as digests. The same as plainc/two_step.py. */
#ifndef PL_TWO_STEP_H
#define PL_TWO_STEP_H
void pl_hmac_sha256_hex(const void *key, size_t key_n, const void *payload, size_t n, char out[65]);
char *pl_path_part(const char *s);

static const char step_letters[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";

/* SHA-1 of up to 119 bytes: all that HMAC of a counter needs */
static void step_sha1(const unsigned char *data, size_t n, unsigned char out[20]) {
    unsigned char m[128] = {0};
    size_t size = n < 56 ? 64 : 128;
    memcpy(m, data, n);
    m[n] = 0x80;
    for (int i = 0; i < 4; i++) m[size - 1 - i] = (unsigned char)((n * 8) >> (8 * i));
    uint32_t h[5] = {0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0};
#define STEP_TURN(x, k) ((x) << (k) | (x) >> (32 - (k)))
    for (const unsigned char *p = m; p < m + size; p += 64) {
        uint32_t w[80], a = h[0], b = h[1], c = h[2], d = h[3], e = h[4];
        for (int i = 0; i < 16; i++)
            w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
        for (int i = 16; i < 80; i++) {
            uint32_t x = w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16];
            w[i] = STEP_TURN(x, 1);
        }
        for (int i = 0; i < 80; i++) {
            uint32_t f = i < 20 ? (b & c) | (~b & d) : i < 40 || i > 59 ? b ^ c ^ d : (b & c) | (b & d) | (c & d);
            uint32_t k = i < 20 ? 0x5A827999 : i < 40 ? 0x6ED9EBA1 : i < 60 ? 0x8F1BBCDC : 0xCA62C1D6;
            uint32_t t = STEP_TURN(a, 5) + f + e + k + w[i];
            e = d, d = c, c = STEP_TURN(b, 30), b = a, a = t;
        }
        h[0] += a, h[1] += b, h[2] += c, h[3] += d, h[4] += e;
    }
#undef STEP_TURN
    for (int i = 0; i < 20; i++) out[i] = (unsigned char)(h[i / 4] >> (24 - 8 * (i % 4)));
}

static unsigned step_code(const unsigned char key[20], uint64_t counter) {
    unsigned char inner[72], outer[84], digest[20];
    for (int i = 0; i < 64; i++) inner[i] = (i < 20 ? key[i] : 0) ^ 0x36, outer[i] = (i < 20 ? key[i] : 0) ^ 0x5c;
    for (int i = 0; i < 8; i++) inner[64 + i] = (unsigned char)(counter >> (56 - 8 * i));
    step_sha1(inner, sizeof inner, digest);
    memcpy(outer + 64, digest, sizeof digest);
    step_sha1(outer, sizeof outer, digest);
    const unsigned char *p = digest + (digest[19] & 15);
    return (((unsigned)p[0] & 127) << 24 | (unsigned)p[1] << 16 | (unsigned)p[2] << 8 | p[3]) % 1000000;
}

char *pl_step_secret(void) {
    unsigned char key[20];
    pl_random_bytes(key, sizeof key);
    char *out = pl_alloc_text(33);
    for (int i = 0; i < 32; i++) {
        int bit = 5 * i, at = bit / 8;
        unsigned two = (unsigned)key[at] << 8 | (at < 19 ? key[at + 1] : 0);
        out[i] = step_letters[two >> (11 - bit % 8) & 31];
    }
    out[32] = 0;
    return out;
}

static const char *step_part(const List *l, int64_t i) {
    return i < l->len ? nz((const char *)(intptr_t)l->items[i]) : "";
}

/* the secret, what was typed, the last code used: the half minute the code is for, or "" for a wrong or used one */
char *pl_step_time(const List *l) {
    const char *secret = step_part(l, 0), *typed = step_part(l, 1);
    unsigned char key[20] = {0};
    unsigned code = 0;
    int digits = 0;
    if (strlen(secret) != 32) return "";
    for (int i = 0; i < 32; i++) {
        const char *at = strchr(step_letters, secret[i]);
        if (!at) return "";
        for (int b = 0; b < 5; b++)
            if ((at - step_letters) >> (4 - b) & 1) key[(5 * i + b) / 8] |= (unsigned char)(128 >> (5 * i + b) % 8);
    }
    for (; *typed; typed++) {
        if (*typed == ' ') continue;
        if (*typed < '0' || *typed > '9' || ++digits > 6) return "";
        code = code * 10 + (unsigned)(*typed - '0');
    }
    if (digits != 6) return "";
    long long now = (long long)time(NULL) / 30, used = strtoll(step_part(l, 2), NULL, 10), found = 0;
    for (long long t = now - 1; t <= now + 1; t++)
        if (t > used && step_code(key, (uint64_t)t) == code && !found) found = t;
    if (!found) return "";
    char out[24];
    snprintf(out, sizeof out, "%lld", found);
    return pl_strdup(out);
}

/* what is kept of a recovery code: ten letters, typed with or without spaces and dashes; "" for another text */
char *pl_step_digest(const char *typed) {
    static const char domain[] = "Plain recovery codes v1";
    char code[10];
    size_t n = 0;
    for (typed = nz(typed); *typed; typed++) {
        char c = *typed >= 'A' && *typed <= 'F' ? (char)(*typed + 32) : *typed;
        if (c == ' ' || c == '-') continue;
        if (n == sizeof code || !strchr("0123456789abcdef", c)) return "";
        code[n++] = c;
    }
    if (n != sizeof code) return "";
    char *digest = pl_alloc_text(65);
    pl_hmac_sha256_hex(domain, sizeof domain - 1, code, n, digest);
    return digest;
}

/* the email and the secret: what the QR code tells the app for codes */
char *pl_step_link(const List *l) {
    const char *who = pl_path_part(named ? app : "App");
    Buf b = {0};
    buf_puts(&b, "otpauth://totp/");
    buf_puts(&b, who);
    buf_puts(&b, ":");
    buf_puts(&b, pl_path_part(step_part(l, 0)));
    buf_puts(&b, "?secret=");
    buf_puts(&b, step_part(l, 1));
    buf_puts(&b, "&issuer=");
    buf_puts(&b, who);
    return buf_take(&b);
}
#endif
