// Real Node stdio DAP client, using the launched compiler adapter, not VS Code UI.
const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
const { existsSync } = require("node:fs");
const path = require("node:path");

const [source, expected, line, marker, program, ...args] = process.argv.slice(2);
const child = spawn(program, args, {
  cwd: path.dirname(source), stdio: ["pipe", "pipe", "pipe"],
});
let buffer = Buffer.alloc(0), seq = 0, messages = [], stderr = "", error;
child.on("error", value => { error = value; });
child.stderr.on("data", data => { stderr += data.toString(); });
child.stdout.on("data", data => {
  buffer = Buffer.concat([buffer, data]);
  try {
    while (true) {
      const split = buffer.indexOf("\r\n\r\n");
      if (split < 0) return;
      const header = /^Content-Length: (\d+)\r\n\r\n$/i.exec(buffer.subarray(0, split + 4).toString());
      if (!header) throw Error("Invalid adapter frame");
      const size = Number(header[1]);
      if (buffer.length < split + 4 + size) return;
      messages.push(JSON.parse(buffer.subarray(split + 4, split + 4 + size).toString()));
      buffer = buffer.subarray(split + 4 + size);
    }
  } catch (value) { error = value; }
});
async function wait(predicate) {
  const deadline = Date.now() + 8000;
  while (Date.now() < deadline) {
    if (error) throw error;
    const value = predicate();
    if (value !== undefined) return value;
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  throw Error("Timed out waiting for adapter: " + stderr);
}
async function receive(predicate) {
  return wait(() => {
    const i = messages.findIndex(predicate);
    return i < 0 ? undefined : messages.splice(i, 1)[0];
  });
}
async function request(command, arguments_ = {}) {
  const id = ++seq;
  const body = Buffer.from(JSON.stringify({ seq: id, type: "request", command, arguments: arguments_ }));
  child.stdin.write(Buffer.concat([Buffer.from("Content-Length: " + body.length + "\r\n\r\n"), body]));
  const reply = await receive(message => message.request_seq === id);
  assert.equal(reply.success, true, JSON.stringify(reply));
  return reply.body;
}
async function event(name) {
  return (await receive(message => message.event === name)).body;
}
(async () => {
  try {
    await request("initialize", { adapterID: "plain" });
    await request("launch", { program: source });
    await event("initialized");
    await request("configurationDone");
    const output = await event("output");
    assert.equal(output.category, "stderr");
    assert.ok(output.output.includes(expected), output.output);
    const stopped = await event("stopped");
    assert.equal(stopped.reason, "exception");
    const exception = await request("exceptionInfo");
    assert.equal(exception.exceptionId, "debugger");
    assert.ok(exception.description.includes(expected), exception.description);
    const stack = await request("stackTrace", { threadId: 1 });
    assert.equal(stack.stackFrames[0].line, Number(line));
    assert.equal(existsSync(marker), false, "process-backed operation executed");
    await request("continue", { threadId: 1 });
    const exited = await event("exited");
    assert.equal(exited.exitCode, 1);
    await event("terminated");
    await request("disconnect", { terminateDebuggee: true });
    const code = await wait(() => child.exitCode === null ? undefined : child.exitCode);
    assert.equal(code, 0);
    assert.equal(existsSync(marker), false, "process ran after disconnect");
    console.log("authored error, clean session exit, no process marker");
  } finally {
    child.stdin.end();
  }
})().catch(value => { console.error(value); process.exitCode = 1; });
