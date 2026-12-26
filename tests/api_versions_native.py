"""Real HTTP and compile-time conflicts for explicitly documented API versions."""
import json
import sqlite3
from pathlib import Path
import subprocess
import tempfile

from rest_api_native import Client, PY, REAL, ROOT, RS, launch

SOURCE = (ROOT / "examples/apps/versioned-orders.eng").read_text()
V1, V2 = "/api/v1/order", "/api/v2/order"
UPDATED = SOURCE.replace("package count (number).", "package count (number) and status.").replace(
    "package count (the parcels of saved).",
    'package count (the parcels of saved) and status "ready".')


def get(a, path, code=200):
    status, headers, raw = a.call("GET", path)
    assert status == code, (path, status, raw)
    assert headers["Content-Type"].startswith("application/json"), (path, headers)
    assert headers["Cache-Control"] == "no-store", (path, headers)
    return raw


def exercise(frontend, where, changed):
    # A list served under a version keeps its own rules.
    source = (UPDATED if changed else SOURCE) + (
        'A draft has an id (number).\n'
        'When someone opens the app, set their drafts to an empty list.\n'
        'The app serves "/api/v2/drafts" for a draft in their drafts by its id.\n'
        'The app answers "/api/v10/order" with legacy as json.\n'
        'When someone posts to "/echo"\n'
        '  reply with status 202.\n'
        '  reply the body of the request.\n'
        "That's all.\n")
    with launch(frontend, source, where) as port:
        old, new = Client(port), Client(port)
        legacy = get(old, V1)
        modern = json.loads(get(new, V2))
        assert json.loads(legacy) == {"reference": "ORD-42", "parcels": 3}
        assert modern == dict({"order_number": "ORD-42", "package_count": 3},
                              **({"status": "ready"} if changed else {})), modern
        docs1 = get(old, "/api/v1/openapi.json")
        docs2 = json.loads(get(new, "/api/v2/openapi.json"))
        for v, doc, path, payload in (
                ("v1", json.loads(docs1), V1, json.loads(legacy)), ("v2", docs2, V2, modern)):
            assert doc["openapi"] == "3.1.0" and doc["info"]["version"] == v, doc
            paths = {V1} if v == "v1" else {V2, "/api/v2/drafts", "/api/v2/drafts/{id}"}
            assert set(doc["paths"]) == paths, doc
            schemas = doc["components"]["schemas"]
            ref = doc["paths"][path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            assert set(schemas) == ({"receipt"} if v == "v1" else {"shipment", "draft"}) and set(schemas[ref.rsplit("/", 1)[-1]]["properties"]) == set(payload)
        all_docs = json.loads(get(old, "/openapi.json"))
        assert set(all_docs["paths"]) == {V1, V2, "/api/v2/drafts", "/api/v2/drafts/{id}", "/api/v10/order"}
        assert old.call("GET", "/api/v10/openapi.json")[0] == 404
        body = b'{"body":"unchanged","count":2}'
        status, _, echoed = old.call("POST", "/echo", body=body)
        assert status == 202 and echoed == body, (status, echoed)
        assert old.call("POST", "/echo", body=body, token=False)[0] == 403
        assert new.call("POST", "/api/v2/drafts", b'{}', token=False)[0] == 403
        assert new.call("POST", "/api/v2/drafts", b'{"id":42}')[0] == 201
        assert json.loads(get(old, "/api/v2/drafts")) == []
        assert json.loads(get(new, "/api/v2/drafts/42")) == {"id": 42}
        assert set(docs2["paths"]["/api/v2/drafts/{id}"]) == {"get", "put", "patch", "delete"}
        return legacy, docs1, modern, docs2


def typed_versions(frontend, where):
    where.mkdir()
    route = "/api/v1/orders/{warehouse}"
    source = (ROOT / "examples/apps/typed-order.eng").read_text().replace(
        "/api/orders/{warehouse}", route) + (
        '\nThe app documents API version "v1".\n'
        'The app documents API version "v2".\n'
        'A readiness has a code (number).\n'
        'Set version status to a new readiness with code 7.\n'
        'The app answers "/api/v2/status" with version status as json.\n')
    with launch(frontend, source, where) as port:
        client = Client(port)
        v1 = get(client, "/api/v1/openapi.json")
        v2 = get(client, "/api/v2/openapi.json")
        combined = json.loads(get(client, "/openapi.json"))
        checked = json.loads(v1)["paths"]
        assert set(checked) == {route}
        assert checked[route] == combined["paths"][route]
        assert set(json.loads(v2)["paths"]) == {"/api/v2/status"}
        body = checked[route]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert body["properties"]["parcels"]["type"] == "integer"
        path = "/api/v1/orders/12?priority=true"
        valid = b'{"reference":"parcel","parcels":3}'
        invalid = b'{"reference":"parcel","parcels":"3"}'
        assert client.call("POST", path, valid, token=False)[0] == 403
        status, _, error = client.call("POST", path, invalid)
        assert status == 400 and json.loads(error)["field"] == "parcels"
        status, _, payload = client.call("POST", path, valid)
        assert status == 201 and json.loads(payload)["parcels"] == 3
        with sqlite3.connect(where / "orders.db") as db:
            assert db.execute("SELECT warehouse, parcels FROM orders").fetchall() == [(12, 3)]
        return v1, v2


def diagnostics(where):
    source = where / "conflict.eng"
    cases = [
        (SOURCE + 'The app documents API version "v1".\n', 'already documents API version'),
        (SOURCE + 'The app documents API version "v3".\n', 'no endpoints for API version'),
        (SOURCE + 'Set receipts to legacy and legacy.\nThe app serves "/api/v1/order" for a receipt in receipts by its reference.\n', 'already has a GET rule'),
        (SOURCE.replace('version "v1"', 'version "v01"'), 'documents API version "v1"'),
        (SOURCE + 'When someone opens "/api/v2/openapi.json", reply "custom".\n',
         '/api/v2/openapi.json" already has a GET rule'),
    ]
    for program, expected in cases:
        source.write_text(program)
        observed = []
        for command in (PY, RS):
            result = subprocess.run([*command, "check", str(source), "--json"], cwd=where, capture_output=True)
            assert result.returncode, result.stdout
            doc = json.loads(result.stdout)
            assert not doc["ok"] and expected in doc["message"], doc
            observed.append((doc["line"], doc["message"]))
        assert observed[0] == observed[1], observed


def main():
    full, typed = [], []
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        for mode in ("reference", "python", "rust") if REAL == "all" else (REAL,):
            where = root / mode
            where.mkdir()
            old, new = [exercise(mode, where, changed) for changed in (False, True)]
            assert old[:2] == new[:2], (old[:2], new[:2])
            assert old[2:] != new[2:]
            typed.append(typed_versions(mode, where / "typed"))
            full.append([tuple(item[2:]) + (json.loads(item[1]),) for item in (old, new)])
            print(mode, "both versions served; v1 bytes unchanged after v2 change; REST/body/status preserved")
        assert all(item == full[0] for item in full)
        assert all(item == typed[0] for item in typed)
        diagnostics(root)
        print("paired conflicting declaration diagnostics match")


if __name__ == "__main__":
    main()
