"""A room between two browsers of two visitors, next to the live screens of the same app."""
import contextlib
import http.client
import os
from pathlib import Path
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.parse

ROOT=Path(__file__).resolve().parents[1]
SOURCE=(ROOT/"examples/apps/websocket-room.eng").read_text()
RUST=Path(sys.argv[1]).resolve()
ASSETS=ROOT/"examples/apps/websocket-room-public"
KEY="dGhlIHNhbXBsZSBub25jZQ=="
ACCEPT="s3pPLMBiTxaQ9kYGzzhZRbK+xOo="


class Visitor:
    def __init__(self,port):
        self.port=port
        self.cookie=""
        self.token=""

    @classmethod
    def ready(cls,port):
        v=cls(port)
        assert v.request()[0]==200
        return v

    def request(self,path="/home",method="GET",body=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.port,timeout=5)
        headers={"Cookie":self.cookie,"X-Plain-CSRF":self.token}
        if body is not None:
            headers["Content-Type"]="application/x-www-form-urlencoded"
        try:
            conn.request(method,path,body=body,headers=headers)
            r=conn.getresponse()
            raw=r.read()
            if c:=r.getheader("Set-Cookie"):
                self.cookie=c.split(";",1)[0]
            self.token=r.getheader("X-Plain-CSRF") or self.token
            return r.status,raw
        finally:
            conn.close()


class Socket:
    def __init__(self,v,path="/ws/updates",origin=None,token=None,version="13"):
        self.s=socket.create_connection(("127.0.0.1",v.port),timeout=4)
        self.f=self.s.makefile("rb")
        host=f"127.0.0.1:{v.port}"
        origin=origin or "http://"+host
        token=v.token if token is None else token
        req=f"GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: {version}\r\nSec-WebSocket-Key: {KEY}\r\nSec-WebSocket-Protocol: plain.live, plain.csrf.{token}\r\nCookie: {v.cookie}\r\n\r\n"
        self.s.sendall(req.encode())
        self.status=int(self.f.readline().split()[1])
        headers={}
        while True:
            line=self.f.readline()
            if line in (b"\r\n",b""):
                break
            k,x=line.split(b":",1)
            headers[k.lower()]=x.strip()
        if self.status==101:
            assert headers[b"sec-websocket-accept"].decode()==ACCEPT
            assert headers[b"sec-websocket-protocol"]==b"plain.live"

    def __enter__(self):return self
    def __exit__(self,*_):
        self.f.close()
        self.s.close()

    def send(self,payload,op=1,masked=True):
        flag=128 if masked else 0
        n=len(payload)
        self.s.sendall(bytes((0x80|op,flag|n))+b"salt"+bytes(b^b"salt"[i%4] for i,b in enumerate(payload))
                       if masked and n<126 else bytes((0x80|op,flag|126))+struct.pack(">H",n)+b"salt"+bytes(b^b"salt"[i%4] for i,b in enumerate(payload))
                       if masked else bytes((0x80|op,n))+payload)

    def receive(self):
        head=self.f.read(2)
        assert len(head)==2,head
        assert head[0]&0x80 and not head[1]&0x80,head
        n=head[1]
        if n==126:n=int.from_bytes(self.f.read(2),"big")
        payload=self.f.read(n)
        assert len(payload)==n
        return head[0]&15,payload

    def close_and_check(self):
        self.send(b"",8)
        assert self.receive()==(8,b"\x03\xe8")
        assert self.f.read(1)==b""


@contextlib.contextmanager
def launch(label,cli,source,folder):
    p=folder/"room.eng"
    p.write_text(source)
    shutil.copytree(ASSETS,folder/ASSETS.name)
    env={**os.environ,"PORT":"0","PLAIN_WEB_THREADS":"2","PLAIN_WEB_EXIT_AFTER":"600","PLAIN_NO_UPDATE_CHECK":"1"}
    if label=="reference":
        cmd=[*cli,"run",str(p)]
    else:
        exe=folder/"room"
        r=subprocess.run([*cli,"build",str(p),"-o",str(exe)],env=env,capture_output=True,timeout=50)
        assert r.returncode==0,(label,r.stderr)
        cmd=[str(exe)]
    proc=subprocess.Popen(cmd,cwd=folder,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
    try:
        assert select.select([proc.stderr],[],[],5)[0]
        line=proc.stderr.readline()
        port=re.search(rb"site is running at http://localhost:(\d+)",line)
        assert port,(label,line,proc.poll())
        yield int(port[1]),proc
    finally:
        if proc.poll() is None:proc.terminate()
        try:proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            proc.kill();proc.communicate()


def sse(port):
    v=Visitor(port);assert v.request()[0]==200
    events=http.client.HTTPConnection("127.0.0.1",port,timeout=4)
    try:
        events.request("GET","/events",headers={"Cookie":v.cookie})
        r=events.getresponse()
        assert r.status==200 and r.getheader("Content-Type")=="text/event-stream"
        assert r.readline().strip()==b"retry: 2000"
        assert r.readline()==b"\n"
        initial=int(r.readline().split()[1]);assert r.readline()==b"\n"
        assert v.request("/tap/mark","POST","_back=%2Fhome")[0]==303
        changed=int(r.readline().split()[1])
        assert changed==initial+1,(initial,changed)
    finally:
        events.close()


def browsers(port):
    chromium=os.environ.get("PLAIN_TEST_CHROMIUM")
    if not chromium:
        return False
    from playwright.sync_api import expect, sync_playwright
    site=f"http://127.0.0.1:{port}"
    with sync_playwright() as pw, contextlib.ExitStack() as ctx:
        engine=pw.chromium.launch(executable_path=chromium,headless=True,
            args=["--no-sandbox","--disable-dev-shm-usage","--disable-background-networking",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        ctx.callback(engine.close)
        a,b=(engine.new_context() for _ in range(2))
        for c in (a,b):
            c.route("**/*",lambda r:r.continue_() if r.request.url.startswith(site+"/") else r.abort())
        pa,pb=a.new_page(),b.new_page()
        for page in (pa,pb):
            page.goto(site+"/room.html")
            expect(page.locator("#status")).to_have_text("Connected")
            page.evaluate("window.wsTestDocument = 197")
        assert a.cookies()[0]["value"]!=b.cookies()[0]["value"]
        pa.locator("#message").fill("from browser A");pa.locator("#submit").click()
        pb.locator('[data-kind="received"]').get_by_text("from browser A").wait_for()
        pb.locator("#message").fill("from browser B");pb.locator("#submit").click()
        pa.locator('[data-kind="received"]').get_by_text("from browser B").wait_for()
        assert pa.evaluate("window.wsTestDocument")==pb.evaluate("window.wsTestDocument")==197
        a.close()
        pb.locator("#message").fill("nobody is left");pb.locator("#submit").click()
        with Socket(Visitor.ready(port)) as peer:
            peer.send(b"after the browser left")
            pb.locator('[data-kind="received"]').get_by_text("after the browser left").wait_for()
        assert pb.evaluate("window.wsTestDocument")==197
    return True


for label,cli in (("reference",[sys.executable,"-B",str(ROOT/"engc.py")]),("Python",[sys.executable,"-B",str(ROOT/"engc.py")]),("Rust",[str(RUST)])):
    with tempfile.TemporaryDirectory() as d, launch(label,cli,SOURCE,Path(d)) as (port,proc):
        sse(port)
        verified=browsers(port)
    print(label+": a room and live screens","in 2 browsers, without loading the page again" if verified else "(no browser)")
