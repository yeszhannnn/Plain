"""Actual HTTP from a client to both native CLIs and Python's reference run."""
import concurrent.futures
import contextlib
import http.client
import json
import os
import pathlib
import re
import select
import sqlite3
import subprocess
import sys
import tempfile
import urllib.parse

ROOT = pathlib.Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B", str(ROOT / "engc.py")]
RS = [str(pathlib.Path(sys.argv[1]).resolve())]
EXAMPLE = (ROOT / "examples/apps/orders-api.eng").read_text()
TEAMS = (ROOT / "examples/apps/teams-api.eng").read_text()
ADDRESS = "/api/orders"
REAL = os.environ.get("REST_FRONTEND", "all")


class Client:
    def __init__(self, port):
        self.port = port
        self.cookie = ""
        self.csrf = ""

    def call(self, method, path, body=None, token=True, media="application/json"):
        headers = {"Cookie": self.cookie} if self.cookie else {}
        if token and self.csrf:
            headers["X-Plain-CSRF"] = self.csrf
        if body is not None:
            headers["Content-Type"] = media
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=4)
        try:
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse()
            data = r.read()
            cookie = r.getheader("Set-Cookie")
            if cookie:
                self.cookie = cookie.split(";", 1)[0]
            self.csrf = r.getheader("X-Plain-CSRF") or self.csrf
            return r.status, r.headers, data
        finally:
            conn.close()

    def send(self, method, path, body=None, **kwargs):
        """The status, the headers and the JSON of the answer."""
        status, headers, data = self.call(method, path, json.dumps(body) if body is not None else None, **kwargs)
        return status, headers, json.loads(data) if data else None

    def sign_up(self, email):
        assert self.call("GET", "/sign-up")[0] == 200
        form = urllib.parse.urlencode({"f-newemail": email, "f-newpassword": "local-only-example", "_back": "/sign-up"})
        assert self.call("POST", "/tap/create-account", form, media="application/x-www-form-urlencoded")[0] == 303
        return self


@contextlib.contextmanager
def launch(frontend, source, where, extra_env=None):
    where.mkdir(exist_ok=True)
    src = where / "order.eng"
    src.write_text(source)
    env = {**os.environ, "PORT": "0", "PLAIN_WEB_EXIT_AFTER": "256",
           "PLAIN_WEB_THREADS": "3", "PLAIN_NO_UPDATE_CHECK": "1"}
    env.update(extra_env or {})
    if frontend == "reference":
        cmd = [*PY, "run", str(src)]
    else:
        exe = where / "app"
        proc = subprocess.run([*(PY if frontend == "python" else RS), "build", str(src), "-o", str(exe)],
                              cwd=where, env=env, capture_output=True, timeout=50)
        assert proc.returncode == 0, (frontend, proc.stderr)
        cmd = [str(exe)]
    p = subprocess.Popen(cmd, cwd=where, env=env, stderr=subprocess.PIPE, stdout=subprocess.PIPE)
    try:
        assert select.select([p.stderr], [], [], 6)[0], frontend
        line = p.stderr.readline()
        port = re.search(rb"site is running at http://localhost:(\d+)", line)
        assert port, (frontend, line, p.poll())
        yield int(port[1])
    finally:
        if p.poll() is None:
            p.terminate()
        try:
            p.communicate(timeout=7)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()


def owners(frontend, where):
    """Each courier has their own orders at one address; an admin has everyone's at another."""
    with launch(frontend, EXAMPLE, where) as port:
        admin, courier, guest = Client(port), Client(port), Client(port)
        docs = json.loads(admin.call("GET", "/openapi.json")[2])
        listed, single = docs["paths"][ADDRESS], docs["paths"][ADDRESS + "/{code}"]
        assert (set(listed), set(single)) == ({"get", "post"}, {"get", "put", "patch", "delete"})
        body = listed["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert body["required"] == ["code", "courier", "parcel_count", "urgent"] and body["additionalProperties"] is False
        assert "required" not in single["patch"]["requestBody"]["content"]["application/json"]["schema"]
        assert listed["get"]["x-plain-access"] == "signed-in"
        assert docs["paths"]["/api/all-orders"]["post"]["x-plain-access"] == "role: admin"
        assert guest.send("GET", ADDRESS)[::2] == (403, {"error": "Forbidden"})
        assert guest.send("POST", ADDRESS, {})[0] == 403
        admin.sign_up("ana@example.com")
        courier.sign_up("bob@example.com")

        def said(client, method, path, body=None, **kwargs):
            status, headers, answer = client.send(method, path, body, **kwargs)
            assert headers["Cache-Control"] == "no-store"
            place = docs["paths"][ADDRESS if path == ADDRESS else ADDRESS + "/{code}"]
            assert str(status) in place[method.lower()]["responses"] or status == 405, (method, path, status)
            return status, answer

        assert said(courier, "GET", ADDRESS) == (200, [])
        order = {"code": "A 1/\u017e", "courier": "bob@example.com", "parcel_count": 3, "note": None, "urgent": False}
        here = ADDRESS + "/" + urllib.parse.quote(order["code"], safe="")
        for bad, status, answer in [
                ({**order, "parcel_count": "3"}, 400, "parcel_count"), ({**order, "parcel_count": 3.5}, 400, "parcel_count"),
                ({**order, "urgent": 1}, 400, "urgent"), ({**order, "code": ""}, 400, "code"), ({**order, "extra": 1}, 400, "extra"),
                ({**order, "courier": None}, 400, "courier"), ({"code": "x", "courier": "bob@example.com", "urgent": True}, 400, "parcel_count")]:
            assert said(courier, "POST", ADDRESS, bad) == (status, {"error": "Invalid request field", "in": "body", "field": answer}), bad
        assert said(courier, "POST", ADDRESS, {**order, "courier": "ana@example.com"}) == (403, {"error": "Not allowed"})
        for raw in (b"[]", b'{"code":1,}', b'{"code":"a"}junk', b'{"code":"a","\\u0063ode":"b"}', b'{"code":"\\uD800"}', b'{"code":"a"}\x00',
                    b'{"code":"\\u0000"}'):
            assert courier.call("POST", ADDRESS, raw)[::2] == (400, b'{"error":"Expected a valid JSON object"}'), raw
        assert courier.call("POST", ADDRESS, b'{"code":"' + b"x" * 65536 + b'"}')[0] == 413
        assert courier.call("POST", ADDRESS, b"{}", media="text/plain")[0] == 415
        assert said(courier, "POST", ADDRESS, order, token=False) == (403, {"error": "Forbidden"})
        assert said(courier, "GET", ADDRESS) == (200, [])

        status, headers, answer = courier.send("POST", ADDRESS, {k: v for k, v in order.items() if k != "note"})
        assert (status, headers["Location"], answer) == (201, here, order)
        assert said(courier, "POST", ADDRESS, order) == (409, {"error": "Already exists"})
        assert said(courier, "GET", here) == (200, order) and said(courier, "GET", ADDRESS) == (200, [order])
        order["note"] = "ring twice"
        assert said(courier, "PATCH", here, {"note": "ring twice"}) == (200, order)
        assert said(courier, "PATCH", here, {"courier": "ana@example.com", "parcel_count": 9}) == (403, {"error": "Not allowed"})
        assert said(courier, "PATCH", here, {"code": "B"}) == (400, {"error": "Invalid request field", "in": "body", "field": "code"})
        assert said(courier, "PATCH", here, {"urgent": None})[0] == 400
        assert said(courier, "GET", here) == (200, order)
        order.update(parcel_count=1, note=None, urgent=True)
        assert said(courier, "PUT", here, {k: v for k, v in order.items() if k != "note"}) == (200, order)
        assert said(courier, "PUT", here, {"note": "x"})[0] == 400

        # someone else's order isn't there for them, and the page changes what the API says
        assert said(admin, "GET", ADDRESS) == (200, [])
        for method, sent in (("GET", None), ("PATCH", {"note": "mine"}), ("PUT", order), ("DELETE", None)):
            assert said(admin, method, here, sent) == (404, {"error": "Not found"})
        page = courier.call("GET", "/order/" + here.rsplit("/", 1)[1])[2].decode()
        assert "Parcels" in page and admin.call("GET", "/order/" + here.rsplit("/", 1)[1])[0] == 404
        assert courier.send("GET", "/api/all-orders")[0] == 403 and courier.send("DELETE", "/api/all-orders/x")[0] == 403
        assert admin.send("GET", "/api/all-orders")[2] == [order]
        moved = admin.send("PATCH", "/api/all-orders/" + here.rsplit("/", 1)[1], {"courier": "ana@example.com"})
        assert moved[0] == 200 and moved[2]["courier"] == "ana@example.com"
        assert said(courier, "GET", ADDRESS) == (200, []) and said(admin, "GET", here)[0] == 200

        for path, allow in ((ADDRESS, "GET, POST"), (here, "GET, PUT, PATCH, DELETE")):
            status, headers, _ = admin.send("OPTIONS", path)
            assert (status, headers["Allow"]) == (405, allow)
        assert said(admin, "DELETE", here, token=False)[0] == 403
        assert said(admin, "DELETE", here) == (204, None) and said(admin, "DELETE", here)[0] == 404

        def add(n):
            clone = Client(port)
            clone.cookie, clone.csrf = courier.cookie, courier.csrf
            return clone.send("POST", ADDRESS, {**order, "code": "race", "parcel_count": n})[0]
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            assert sorted(pool.map(add, range(1, 5))) == [201, 409, 409, 409]
        return docs


def teams(frontend, where):
    """Several organizations: a function says which teams are open to someone, and the API and the screens follow it."""
    with launch(frontend, TEAMS, where) as port:
        kim, sam, alex = (Client(port).sign_up(who + "@example.com") for who in ("kim", "sam", "alex"))
        seen = [[o["code"] for o in c.send("GET", ADDRESS)[2]] for c in (kim, sam, alex)]
        assert seen == [["S-1"], ["N-1"], ["N-1", "S-1"]], seen
        assert kim.send("PATCH", ADDRESS + "/N-1", {"status": "mine"})[0] == 404
        assert kim.send("PATCH", ADDRESS + "/S-1", {"team": "north"})[0] == 403
        assert alex.send("PATCH", ADDRESS + "/S-1", {"team": "north"})[0] == 200
        assert kim.send("GET", ADDRESS)[2] == [] and kim.call("GET", "/team/north")[0] == 404
        assert b"S-1" in sam.call("GET", "/team/north")[2]


KEPT = """the app is called "Tasks".
the app keeps tasks in the database "tasks.db".
the app declares a unique index for "tasks" on "title".
a task has a code (text), a title (text) and a size (decimal).
a thing has a name (text) and a color (text).
when someone opens the app, add a new thing with name "first" and color "red" to their things.
the app serves "/api/v1/tasks" for a task in the tasks where the size of the task is at least 1 by its code.
the app serves "/api/things" for a thing in their things by its name.
the app documents API version "v1".
on the "Home" screen
  show a heading "Tasks".
that's all.
"""


def kept(frontend, where):
    """A list in a database stays there, a unique index answers 409, and their things are each visitor's own."""
    first = {"code": "a", "title": "Paint", "size": 1.5}
    with launch(frontend, KEPT, where) as port:
        one, two = Client(port), Client(port)
        assert one.send("GET", "/api/v1/tasks")[2] == []
        assert one.send("POST", "/api/v1/tasks", first)[0] == 201
        assert one.send("POST", "/api/v1/tasks", {**first, "code": "b"})[::2] == (409, {"error": "Already exists"})
        assert one.send("POST", "/api/v1/tasks", {"code": "b", "title": "Sand", "size": 2})[0] == 201
        assert one.send("PATCH", "/api/v1/tasks/b", {"title": "Paint"})[::2] == (409, {"error": "Already exists"})
        assert one.send("PATCH", "/api/v1/tasks/b", {"size": 0.5, "title": "Lost"})[0] == 403
        assert one.send("DELETE", "/api/v1/tasks/a")[0] == 204
        assert one.send("GET", "/api/v1/tasks")[2] == [{"code": "b", "title": "Sand", "size": 2.0}]
        assert set(json.loads(one.call("GET", "/api/v1/openapi.json")[2])["paths"]) == {"/api/v1/tasks", "/api/v1/tasks/{code}"}
        assert one.send("DELETE", "/api/things/first")[0] == 204
        assert one.send("GET", "/api/things")[2] == [] and two.send("GET", "/api/things")[2] == [{"name": "first", "color": "red"}]
    with sqlite3.connect(where / "tasks.db") as db:
        assert db.execute("SELECT code, title, size FROM tasks").fetchall() == [("b", "Sand", 2.0)]
    with launch(frontend, KEPT, where) as port:
        again = Client(port)
        again.send("GET", "/api/v1/tasks")
        assert again.send("PUT", "/api/v1/tasks/b", {"code": "b", "title": "Polish", "size": 4})[0] == 200
        assert again.send("GET", "/api/v1/tasks/b")[2] == {"code": "b", "title": "Polish", "size": 4.0}


def roles(frontend, where):
    """Everyone signed in reads the list; only an admin changes it."""
    source = EXAMPLE.replace('can use "/api/all-orders"', 'can change "/api/all-orders"')
    order = {"code": "A", "courier": "x", "parcel_count": 1, "urgent": False}
    with launch(frontend, source, where) as port:
        admin, courier, guest = Client(port), Client(port), Client(port)
        admin.sign_up("ana@example.com")
        courier.sign_up("bob@example.com")
        path = json.loads(guest.call("GET", "/openapi.json")[2])["paths"]["/api/all-orders"]
        assert (path["get"]["x-plain-access"], path["post"]["x-plain-access"]) == ("signed-in", "role: admin")
        assert guest.send("GET", "/api/all-orders")[0] == 403
        assert courier.send("POST", "/api/all-orders", order)[0] == 403
        assert admin.send("POST", "/api/all-orders", order)[0] == 201
        assert courier.send("GET", "/api/all-orders/A")[0] == 200
        assert [courier.send(m, "/api/all-orders/A", b)[0] for m, b in (("PATCH", {}), ("PUT", order), ("DELETE", None))] == [403] * 3
        assert admin.send("DELETE", "/api/all-orders/A")[0] == 204


if __name__ == "__main__":
    def everything(frontend):
        with tempfile.TemporaryDirectory() as d:
            where = pathlib.Path(d)
            with concurrent.futures.ThreadPoolExecutor(4) as pool:
                runs = [pool.submit(f, frontend, where / f.__name__) for f in (owners, teams, kept, roles)]
                docs = [r.result() for r in runs][0]
        print(frontend, "own rows, teams, database, unique index and roles OK", flush=True)
        return docs
    results = [everything(f) for f in ("python", "rust", "reference") if REAL in ("all", f)]
    assert all(x == results[0] for x in results)
