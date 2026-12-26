"use strict";
const MAX_SOURCE = 8192;
const MAX_STDIN = 8192;
const MAX_VIRTUAL_NAME = 64;
const MAX_VIRTUAL_TEXT = 8192;
const MAX_OUTPUT = 64 * 1024;
const EXPECTED = ["number", "text", "line"];

self.onmessage = async ({ data: { compiler, source, mode, stdin = "", virtualFile = null } }) => {
  try {
    const sourceBytes = new TextEncoder().encode(source);
    if (sourceBytes.length > MAX_SOURCE) throw new Error("The offline editor accepts at most 8192 UTF-8 bytes.");
    if (typeof stdin !== "string") throw new Error("Prewritten input must be text.");
    if (mode === 2 && stdin.length > MAX_STDIN) throw new Error("Offline prewritten input accepts at most 8192 UTF-8 bytes and 256 lines.");
    const inputBytes = new TextEncoder().encode(mode === 2 ? stdin : "");
    stdin = "";
    if (inputBytes.length > MAX_STDIN) throw new Error("Offline prewritten input accepts at most 8192 UTF-8 bytes and 256 lines.");
    const enabled = mode === 2 && virtualFile !== null;
    if (enabled && (virtualFile.enabled !== true || typeof virtualFile.name !== "string" || typeof virtualFile.text !== "string")) {
      throw new Error("Virtual input requires an explicit enabled Run.");
    }
    if (enabled && (virtualFile.name.length > MAX_VIRTUAL_NAME || virtualFile.text.length > MAX_VIRTUAL_TEXT)) {
      throw new Error("Virtual file input is limited to a 64-byte basename and 8192 UTF-8 text bytes.");
    }
    const resourceEncoder = new TextEncoder();
    const nameBytes = resourceEncoder.encode(enabled ? virtualFile.name : "");
    const textBytes = resourceEncoder.encode(enabled ? virtualFile.text : "");
    virtualFile = null;
    if (nameBytes.length > MAX_VIRTUAL_NAME || textBytes.length > MAX_VIRTUAL_TEXT) {
      throw new Error("Virtual file input is limited to a 64-byte basename and 8192 UTF-8 text bytes.");
    }
    const { exports: e } = await WebAssembly.instantiate(compiler);
    new Uint8Array(e.memory.buffer).set(sourceBytes, e.plain_browser_input());
    new Uint8Array(e.memory.buffer).set(inputBytes, e.plain_browser_stdin());
    new Uint8Array(e.memory.buffer).set(nameBytes, e.plain_browser_virtual_name());
    new Uint8Array(e.memory.buffer).set(textBytes, e.plain_browser_virtual_text());
    let size;
    try {
      size = e.plain_browser_request_with_resources(sourceBytes.length, mode, inputBytes.length,
        Number(enabled), nameBytes.length, textBytes.length);
    } finally {
      inputBytes.fill(0);
      nameBytes.fill(0);
      textBytes.fill(0);
    }
    if (size > 256 * 1024) throw new Error("Compiler response exceeded its limit.");
    const answer = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(
      new Uint8Array(e.memory.buffer, e.plain_browser_output(), size)));
    if (!answer.ok) {
      throw new Error((answer.line ? "line " + answer.line + ": " : "") + answer.message);
    }
    if (mode !== 2) {
      postMessage({ done: mode === 0 ? "No problems found.\n" : answer.explain + "\n" });
      return;
    }
    if (typeof answer.console === "string") {
      if (typeof answer.runtime_error === "string") {
        postMessage({out: answer.console, error: answer.runtime_error});
      } else {
        postMessage({done: answer.console || true});
      }
      return;
    }
    const program = await WebAssembly.compile(Uint8Array.from(answer.wasm));
    const imports = WebAssembly.Module.imports(program);
    if (imports.length !== 3 || imports.some((imp, i) =>
      imp.module !== "host" || imp.kind !== "function" || imp.name !== EXPECTED[i])) {
      throw new Error("Program requested unavailable capabilities.");
    }
    let firstLine = true;
    let count = 0, pending = "", staged = "", last = "";
    function flush() {
      if (pending) postMessage({ out: pending });
      pending = "";
    }
    const encoder = new TextEncoder();
    let stagedBytes = 0;
    function write(text) {
      const bytes = encoder.encode(text).length;
      if (bytes > MAX_OUTPUT - count - stagedBytes) {
        throw new Error("The program exceeded the output limit.");
      }
      stagedBytes += bytes;
      staged += text;
    }
    const space = (char) => char === " " || char === "\t" || char === "\r" || char === "\n";
    // Match the native console's punctuation-aware joining, including across flushes.
    function piece(text) {
      if (!text) return;
      if (last && !space(last) && !"([".includes(last) &&
          !space(text[0]) && !".,!?;:)]".includes(text[0])) write(" ");
      write(text);
      last = text[text.length - 1];
    }
    const { exports } = await WebAssembly.instantiate(program, { host: {
      number: (value) => piece(String(value)),
      text: (index) => {
        if (index < 0) {
          throw new Error("line " + (-index) + ": Division by zero.");
        }
        piece(answer.texts[index]);
      },
      line: () => {
        write("\n");
        count += stagedBytes;
        stagedBytes = 0;
        pending += staged;
        staged = "";
        last = "";
        if (firstLine || pending.length >= 1024) flush();
        firstLine = false;
      }
    } });
    postMessage({ running: true });
    try { exports.run(); } finally { flush(); }
    postMessage({ done: true });
  } catch (error) {
    postMessage({ error: error instanceof WebAssembly.RuntimeError ?
      "The program or compiler reached a local execution limit." : error.message });
  }
};
