"""WebSocket rooms in the interpreter: what one page sends, the other pages in the room hear (runtime/websocket_room.h)."""
import base64
import hashlib
import hmac
import json
import re
import select
import socket
import threading
import time

PAYLOAD, WAITING, BURST = 16384, 262144, 64


class Peer:
    def __init__(self, visitor, room, accept, email, account):
        self.visitor, self.room, self.accept, self.email, self.account = visitor, room, accept, email, account
        self.closing, self.out, self.waiting = 0, [], 0
        self.wake, self.woken = socket.socketpair()
        self.wake.setblocking(False)

    def tell(self):
        try:
            self.wake.send(b"x")
        except OSError:
            pass

    def cut(self, code):
        self.closing = self.closing or code
        self.tell()

    def put(self, op, data):
        if self.closing:
            return
        if self.waiting + len(data) > WAITING:
            return self.cut(1013)
        self.out.append(frame(op, data))
        self.waiting += len(data)
        self.tell()


def frame(op, data):
    size = bytes([len(data)]) if len(data) <= 125 else b"\x7e" + len(data).to_bytes(2, "big")
    return bytes([0x80 | op]) + size + data


def account_of(accounts, email):
    return next((a for a in json.loads(accounts) if a.get("email") == email), None)


class Refused(Exception):
    """The answer instead: a status and why."""


class Cut(Exception):
    """The code to close with."""


class Rooms:
    def __init__(self):
        self.lock, self.peers = threading.Lock(), []

    def open(self, ctx, token, origin, room, accounts=None, email=None):
        """A page asks for the room. Its peer is among the others at once, so no change of its account is missed."""
        ask = ctx["headers"]
        key = ask.get("Sec-WebSocket-Key", "")
        if ctx["new"] or not own_page(ask, origin) or \
                not hmac.compare_digest(ask.get("Sec-WebSocket-Protocol", "").encode(), f"plain.live, plain.csrf.{token}".encode()):
            raise Refused(403, "Forbidden")
        if ctx["body"] or "upgrade" not in [w.strip().lower() for w in ask.get("Connection", "").split(",")] or \
                ask.get("Upgrade", "").lower() != "websocket" or ask.get("Sec-WebSocket-Version") != "13" or \
                not re.fullmatch("[A-Za-z0-9+/]{21}[AQgw]==", key):
            raise Refused(400, "Invalid WebSocket upgrade")
        accept = base64.b64encode(hashlib.sha1(key.encode() + b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").digest()).decode()
        peer = Peer(ctx["chat"], room, accept, email, account_of(accounts, email) if accounts else None)
        with self.lock:
            self.peers.append(peer)
        return peer

    def revoke(self, visitor):
        with self.lock:
            for peer in self.peers:
                if peer.visitor == visitor:
                    peer.cut(1008)

    def accounts(self, accounts):
        with self.lock:
            for peer in self.peers:
                if peer.email is not None and account_of(accounts, peer.email) != peer.account:
                    peer.cut(1008)

    def deliver(self, sender, data):
        with self.lock:
            for peer in self.peers:
                if peer is not sender and peer.room == sender.room:
                    peer.put(1, data)

    def leave(self, peer):
        with self.lock:
            if peer in self.peers:
                self.peers.remove(peer)
        peer.wake.close()
        peer.woken.close()

    def serve(self, peer, sock, done):
        """The page's own thread: hears it and sends what waits for it, until either side leaves."""
        arrived, parts, heard, asked, began, burst, burst_at = b"", None, time.monotonic(), False, 0, 0, 0
        try:
            sock.settimeout(10)
            sock.sendall(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: "
                         + peer.accept.encode() + b"\r\nSec-WebSocket-Protocol: plain.live\r\n\r\n")
            while True:
                with self.lock:
                    if done.is_set():
                        peer.closing = peer.closing or 1001
                    out, peer.out, peer.waiting, closing = peer.out, [], 0, peer.closing
                if closing:
                    out.append(frame(8, closing.to_bytes(2, "big")))
                    sock.settimeout(1)
                if out:
                    sock.sendall(b"".join(out))
                if closing:             # closing with something unread would take the code back: read on until the page closes too
                    sock.shutdown(socket.SHUT_WR)
                    end = time.monotonic() + 2
                    while time.monotonic() < end and sock.recv(65536):
                        pass
                    return
                ready = [sock] if getattr(sock, "pending", int)() else select.select([sock, peer.woken], [], [], 0.5)[0]
                now = time.monotonic()
                if peer.woken in ready:
                    peer.woken.recv(4096)
                if sock in ready:
                    more = sock.recv(PAYLOAD)
                    if not more:
                        return
                    if not arrived and parts is None:
                        began = now
                    arrived, heard, asked = arrived + more, now, False
                try:
                    while (one := read_frame(arrived, parts)) is not None:
                        op, data, last, arrived = one
                        began = now
                        if now - burst_at >= 1:
                            burst, burst_at = 0, now
                        burst += 1
                        if burst > BURST:
                            raise Cut(1008)
                        if op == 9:
                            with self.lock:
                                peer.put(10, data)
                        elif op < 8:
                            parts = (parts or b"") + data
                            if last:
                                said, parts = parts, None
                                utf8(said)
                                self.deliver(peer, said)
                    if (arrived or parts is not None) and now - began >= 10:
                        raise Cut(1008)
                    if now - heard >= 60:
                        return
                    if now - heard >= 25 and not asked:
                        asked = True
                        with self.lock:
                            peer.put(9, b"")
                except Cut as why:
                    with self.lock:
                        peer.cut(why.args[0])
        except OSError:
            pass
        finally:
            self.leave(peer)


def utf8(data):
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise Cut(1007) from None


def read_frame(b, parts):
    """The first frame that arrived: (its kind, its data, whether the message ends with it, the rest), or None."""
    if len(b) < 2:
        return None
    op, last, size, at = b[0] & 15, bool(b[0] & 0x80), b[1] & 127, 2
    if b[0] & 0x70 or not b[1] & 0x80 or (op >= 8 and (not last or size > 125)):
        raise Cut(1002)
    if op == 2:
        raise Cut(1003)
    if 2 < op < 8 or op > 10 or (op == 1 and parts is not None) or (op == 0 and parts is None):
        raise Cut(1002)
    if size == 127:
        raise Cut(1009)
    if size == 126:
        if len(b) < 4:
            return None
        size, at = int.from_bytes(b[2:4], "big"), 4
        if size < 126:
            raise Cut(1002)
    if size > PAYLOAD or (op < 8 and len(parts or b"") + size > PAYLOAD):
        raise Cut(1009)
    if len(b) < at + 4 + size:
        return None
    mask, data = b[at:at + 4], b[at + 4:at + 4 + size]
    data = bytes(x ^ mask[i & 3] for i, x in enumerate(data))
    if op == 8:
        code = int.from_bytes(data[:2], "big") if size >= 2 else 1000
        if size == 1 or code < 1000 or code >= 5000 or 1004 <= code <= 1006 or 1015 <= code < 3000:
            raise Cut(1002)
        utf8(data[2:])
        raise Cut(code)
    return op, data, last, b[at + 4 + size:]


def own_page(ask, origin):
    """Whether the page that asks is one of this site's own: browsers always say where it is from."""
    host = ask.get("Host", "")
    if origin in ("http://", "https://"):          # no PLAIN_PUBLIC_ORIGIN: the address the page itself came from
        if not re.fullmatch(r"[a-zA-Z0-9._:\[\]-]{1,255}", host):
            return False
        origin += host
    return ask.get("Origin", "").lower() == origin.lower()
