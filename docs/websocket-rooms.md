# WebSocket rooms

An app's screens are live without this: when what the app keeps changes, every open screen shows it. A room is for messages
that nobody keeps, sent by a script of your own: where the other cursors are, who is typing, the moves of a game.

```plain
the app opens a WebSocket room at "/ws/updates".
```

What one page sends to the room, every other page in it hears. In an app with accounts only someone signed in can join; add
`for "operator"` at the end to let in only that role. An app can have several rooms.

## Joining from a script

```js
const page = await fetch("/home", {cache: "no-store"});
const room = new WebSocket(location.origin.replace(/^http/, "ws") + "/ws/updates",
                           ["plain.live", "plain.csrf." + page.headers.get("X-Plain-CSRF")]);
room.onmessage = event => show(event.data);
room.send("hello");
```

The second name proves that the page belongs to this visitor and this site: every answer of the app has it in the header
`X-Plain-CSRF`. Messages are written by other people, so put them on the page with `textContent`, never as HTML. A complete
page that also connects again by itself is in `examples/apps/websocket-room-public`; run `websocket-room.eng` next to it and
open `/room.html` in two windows.

## Where it works

Everywhere the app does: `ws://` in development, `wss://` with the app's own HTTPS or behind a proxy. A proxy has to pass
`Upgrade` and `Connection` on, and `PLAIN_PUBLIC_ORIGIN` has to say the public address (`https://app.example.com`), because the
app only lets in pages from its own address. For nginx:

```
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
}
```

Rooms belong to one running copy of the app: several copies on one database don't pass messages to each other.

## When a connection ends

| Code | Why |
|---|---|
| 1001 | the app is stopping |
| 1008 | the visitor signed in or out, their account changed or is gone, or the page sent over 64 messages in a second |
| 1009 | a message is longer than 16 KB |
| 1003, 1007 | a message isn't text |
| 1013 | the page reads too slowly: over 256 KB waited for it |

A script should connect again after any of them except 1003, 1007 and 1009; joining checks the account anew. A page that says
nothing for a while is asked whether it is still there, which browsers answer by themselves, and let go after a minute of
silence. A slow page never holds the others up.

A page that can't join gets 403 (not from this site, no session, or no right to it) or 503 (over 8192 open pages).

A room can't be in an app with [owned or workspace records](../SPEC.md).
