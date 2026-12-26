"""Bounded raw JSON objects for session resources, matching runtime/rest_api.h."""

import hmac
import json

MAX_BYTES = 65536
MAX_FIELDS = 128
MAX_DEPTH = 32
WS = " \t\r\n"


class Pairs(list):
    pass


def no_constant(_):
    raise ValueError("non-JSON constant")


DECODER = json.JSONDecoder(object_pairs_hook=Pairs, parse_constant=no_constant,
                           parse_int=str, parse_float=str)


def verify(value, depth=0):
    if depth > MAX_DEPTH:
        raise ValueError("nested value")
    if isinstance(value, Pairs):
        for key, child in value:
            verify(key)
            verify(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            verify(child, depth + 1)
    elif isinstance(value, str):
        if "\0" in value or any(0xD800 <= ord(c) <= 0xDFFF for c in value):
            raise ValueError("unsupported string")


def members(text):
    value = DECODER.decode(text.strip(WS))
    if not isinstance(value, Pairs) or len(value) > MAX_FIELDS:
        raise ValueError("expected object")
    verify(value)
    fields = {}
    i = len(text) - len(text.lstrip(WS)) + 1
    for key, unused in value:
        i += len(text[i:]) - len(text[i:].lstrip(WS))
        start = i
        _, i = DECODER.raw_decode(text, i)
        colon = text.index(":", i)
        i = colon + 1
        i += len(text[i:]) - len(text[i:].lstrip(WS))
        _, i = DECODER.raw_decode(text, i)
        if key in fields:
            raise ValueError("duplicate name")
        fields[key] = text[start:i]
        while i < len(text) and text[i] in WS:
            i += 1
        i += 1
    return fields


def reply(ctx, status, body, **headers):
    ctx["status"] = status
    ctx["json_reply"] = True
    ctx["rest_headers"] = list(headers.items())
    if body is not None:
        ctx["reply"].append(body)


def api_reply(ctx, parts, token):
    """The answer of a rule for a list the app serves: it takes the place of what the rule said before."""
    status, body, *more = parts
    ctx["reply"].clear()
    names = {"201": "Location", "405": "Allow"}
    reply(ctx, int(status), body or None, **({names[status]: more[0]} if more else {}))
    return ""


def api_token(ctx, parts, token):
    supplied = ctx["headers"].get_all("X-Plain-CSRF", [])
    if len(supplied) == 1 and hmac.compare_digest(supplied[0].strip().encode(), token.encode()):
        return "ok"
    reply(ctx, 403, '{"error":"Forbidden"}')
    return ""


def api_field(ctx, parts, token):
    reply(ctx, 400, json.dumps({"error": "Invalid request field", "in": "body", "field": parts[0]},
                               ensure_ascii=False, separators=(",", ":")))
    return ""


def read(ctx, now, key, kind):
    """The JSON that was sent, checked to be a whole thing of the kind (now: the thing as it is, when only some of its
    fields are sent). "" when it is refused, with the answer made."""
    from .values import KINDS, fits
    media = ctx["headers"].get_all("Content-Type", [])
    if len(media) != 1 or media[0].split(";", 1)[0].strip().lower() != "application/json":
        reply(ctx, 415, '{"error":"Expected application/json"}')
        return ""
    if len(ctx["body"]) > MAX_BYTES:
        reply(ctx, 413, '{"error":"JSON object too large"}')
        return ""
    try:
        sent = members(ctx["body"].decode("utf-8"))
    except (ValueError, RecursionError):
        reply(ctx, 400, '{"error":"Expected a valid JSON object"}')
        return ""
    values = json.loads("{" + ",".join(sent.values()) + "}")
    fields = {said.replace(" ", "_"): t for _, said, t in KINDS[kind.name[5:]]}
    for name in sent:
        if name not in fields or not fits(values[name], fields[name]) or name == key and values[name] == "":
            return api_field(ctx, [name], "")
    if now:
        return "{" + ",".join([*(pair for name, pair in members(now).items() if name not in sent), *sent.values()]) + "}"
    for name, t in fields.items():
        if name not in sent and t.name != "Maybe":
            return api_field(ctx, [name], "")
    return "{" + ",".join(sent.values()) + "}"
