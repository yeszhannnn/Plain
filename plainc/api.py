"""Compile OpenAPI documentation from the types of an app's JSON replies."""

import json

from .core import Builtin, stmt_exprs, walk_expr, walk_stmts
from .errors import EngError


def api_schemas(prog, types):
    versions = dict.fromkeys(
        e.args[0].value
        for st in walk_stmts(prog) for expr in stmt_exprs(st) for e in walk_expr(expr)
        if isinstance(e, Builtin) and e.name == "api_schema" and e.args)
    return openapi(prog, types), {v: openapi(prog, types, v) for v in versions}

def openapi(prog, types, version=None):
    prefix = f"/api/{version}"

    def included(path):
        return version is None or path == prefix or path.startswith(prefix + "/")

    components = {}
    media = "application/json"

    def schema(t):
        name = t.name
        if name.startswith("Kind:"):
            kind = name[5:]
            if kind not in components:
                components[kind] = {}
                info = types.kinds.by_name[kind]
                properties = {info.field_display[f].replace(" ", "_"): schema(ft)
                              for f, ft in types.kind_fields(info)}
                components[kind].update(type="object", properties=properties, required=list(properties))
            return {"anyOf": [{"$ref": "#/components/schemas/" + kind}, {"type": "null"}]}
        if name == "List":
            return {"type": "array", "items": schema(t.args[0])}
        if name == "Map":
            return {"type": "object", "additionalProperties": schema(t.args[1])}
        if name == "Maybe":
            return {"anyOf": [schema(t.args[0]), {"type": "null"}]}
        kind = {"Int": "integer", "Text": "string", "Bool": "boolean",
                "Float": "number", "Ratio": "number"}.get(name)
        return {"type": "number" if name.startswith("Money:") else kind or "null"}

    def response(description, content):
        return {"description": description, "content": {media: {"schema": content}}}

    def records(t, address, key, reading, writing):
        """A list the app serves: the list and new things at its address, each thing at its own."""
        if t.name != "List" or not t.args[0].name.startswith("Kind:"):
            raise EngError("An app API serves a list of things with fields.", st.line, st.file)
        thing = schema(t.args[0])["anyOf"][0]
        kind = t.args[0].name[5:]
        info = types.kinds.by_name[kind]
        needed = [info.field_display[f].replace(" ", "_") for f, ft in types.kind_fields(info) if ft.name != "Maybe"]
        some = {"type": "object", "properties": components[kind]["properties"], "additionalProperties": False}
        whole = {**some, "required": needed}
        err = {"type": "object", "properties": {"error": {"type": "string"}, "in": {"type": "string"}, "field": {"type": "string"}},
               "required": ["error"]}
        says = {"400": "A field is missing, unknown or of another type.", "403": "Forbidden.", "404": "There is no such thing.",
                "409": "One with this address already exists.", "413": "The JSON object is too large.",
                "415": "Expected application/json."}
        token = {"name": "X-Plain-CSRF", "in": "header", "required": True, "schema": {"type": "string"}}
        one = {"name": key, "in": "path", "required": True, "schema": {"type": "string"}}

        def op(code, good, errors, access, parameters, body=None):
            out = {"responses": {code: good, **{e: response(says[e], err) for e in errors}}, "x-plain-access": access}
            if parameters:
                out["parameters"] = parameters
            if body:
                out["requestBody"] = {"required": True, "content": {media: {"schema": body}}}
            return out

        denied = [] if reading == "session" else ["403"]
        made = response("Added.", thing)
        made["headers"] = {"Location": {"schema": {"type": "string"}}}
        now = response("The thing as it is now.", thing)
        paths[address] = {
            "get": op("200", response("The things of the list.", {"type": "array", "items": thing}), denied, reading, []),
            "post": op("201", made, ["400", "403", "409", "413", "415"], writing, [token], whole)}
        change = ["400", "403", "404", "409", "413", "415"]
        paths[address + "/{" + key + "}"] = {
            "get": op("200", response("One thing.", thing), denied + ["404"], reading, [one]),
            "put": op("200", now, change, writing, [one, token], whole),
            "patch": op("200", now, change, writing, [one, token], some),
            "delete": op("204", {"description": "Removed."}, ["403", "404"], writing, [one, token])}

    paths = {}
    checked = {}
    for st in walk_stmts(prog):
        for expr in stmt_exprs(st):
            for e in walk_expr(expr):
                if not isinstance(e, Builtin):
                    continue
                if e.name == "api_records":
                    value, *said = e.args
                    address, key, reading, writing = (x.value for x in said)
                    if included(address):
                        records(types.of(value), address, key, reading, writing)
                    continue
                if e.name == "api_typed":
                    from .typed_request import operation
                    encoded, address, access = e.args
                    checked[address.value] = operation(access.value, encoded.value)
                    continue
                if e.name != "api_data":
                    continue
                value, path = e.args
                if not included(path.value):
                    continue
                t = types.of(value)
                while t.name == "Maybe":
                    t = t.args[0]
                if t.name in ("Function", "Job", "Nothing"):
                    raise EngError("An app API answers with data, like text, a list or a thing.", st.line, st.file)
                success = schema(t)
                if t.name.startswith("Kind:"):
                    success = success["anyOf"][0]
                responses = {"200": response("The app's data.", success)}
                if types.of(value).name == "Maybe" or t.name.startswith("Kind:"):
                    responses["404"] = response("The value is missing.", {"type": "object",
                                                "properties": {"error": {"type": "string"}}, "required": ["error"]})
                paths[path.value] = {"get": {"responses": responses}}
    for address, op in checked.items():
        paths.setdefault(address, {})["post"] = op
    if version is not None:
        paths = {path: op for path, op in paths.items() if included(path)}
    return json.dumps({"openapi": "3.1.0", "info": {"title": "Plain app API", "version": version or "1"},
                       "paths": paths, "components": {"schemas": components}},
                      ensure_ascii=False, separators=(",", ":"))
