"use strict";
const statusLine = document.querySelector("#status");
const form = document.querySelector("#send");
const message = document.querySelector("#message");
const button = document.querySelector("#submit");
const messages = document.querySelector("#messages");
const mark = (kind, value) => {
    const item = document.createElement("li");
    item.dataset.kind = kind;
    item.textContent = value;
    messages.append(item);
    if (messages.children.length > 64) messages.firstElementChild.remove();
};
let room = null, wait = 500;
const connect = async () => {
    const response = await fetch("/home", {cache: "no-store"});
    const csrf = response.headers.get("X-Plain-CSRF");
    if (!response.ok || !csrf) throw new Error("No visitor session");
    const address = location.origin.replace(/^http/, "ws") + "/ws/updates";
    room = new WebSocket(address, ["plain.live", "plain.csrf." + csrf]);
    room.addEventListener("open", () => {
        statusLine.textContent = "Connected";
        button.disabled = false;
        wait = 500;
    });
    room.addEventListener("message", event => mark("received", event.data));
    room.addEventListener("close", again);
};
// The connection may end (a lost network, a new version of the app): ask again, more and more seldom.
const again = () => {
    statusLine.textContent = "Disconnected";
    button.disabled = true;
    setTimeout(() => connect().catch(again), wait);
    wait = Math.min(2 * wait, 30000);
};
form.addEventListener("submit", event => {
    event.preventDefault();
    if (!room || room.readyState !== WebSocket.OPEN || !message.value) return;
    room.send(message.value);
    mark("sent", message.value);
    message.value = "";
});
connect().catch(again);
