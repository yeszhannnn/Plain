import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { Worker } from 'node:worker_threads';
const globals = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), globals);
const { wasm, worker, examples } = globals.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);
async function run(source, stdin="", mode=2) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, {self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message)});
    await self.onmessage({data: {source, compiler, mode, stdin}});
    return messages;
}
const quiz = examples.find(e => e.name === 'quiz');
assert.equal(quiz.run,false);
assert.equal(quiz.transcript,true);
assert.equal((await run(quiz.source,"secret",0)).at(-1).done, 'No problems found.\n');
assert.ok((await run(quiz.source,"secret",1)).at(-1).done);
const fixture = fs.readFileSync(new URL('../examples/quiz.input', import.meta.url), 'utf8');
assert.equal((await run(quiz.source,fixture)).at(-1).done,
    fs.readFileSync(new URL('../examples/quiz.expected', import.meta.url), 'utf8'));
assert.equal((await run(quiz.source,"Sophie\nwrong\n17\n56\n")).at(-1).done, "What is your name? How old are you? Please type a whole number.\nHow old are you? Hi Sophie! Next year you will be 18.\nWhat is 7 times 8? Correct!\n");
const neutral = fs.readFileSync(new URL('offline_input_preview.eng', import.meta.url), 'utf8');
assert.equal((await run(neutral,"Café 😀\n0000000000000000000\n -7 \n.5\n+2.125\n")).at(-1).done, "Name? Count? Please type a whole number.\nCount? Price? Please type a number.\nPrice? Name: Café 😀\nCount: -6\nPrice: 2.38\nLast? input: There is no more input to read.\n");
const eof = await run(quiz.source);
assert.equal(eof.at(-1).out,'What is your name? ');
assert.match(eof.at(-1).error,/There is no more input to read/);
const textOnly = 'ask "Answer?" and remember the answer as item.\nsay "Received:" and then item.';
assert.equal((await run(textOnly,'\n')).at(-1).done,'Answer? Received:\n');
assert.equal((await run(textOnly,'é😀\r\n')).at(-1).done,'Answer? Received: é😀\n');
assert.equal((await run(textOnly,'final')).at(-1).done,'Answer? Received: final\n');
for (const bad of ['a'.repeat(8193),'\n'.repeat(257)]) {
    assert.match((await run(textOnly,bad)).at(-1).error,/8192 UTF-8 bytes and 256 lines/);
}
for (const bad of ['a\0b','a\rb','a\r\r\n']) {
    assert.match((await run(textOnly,bad)).at(-1).error,/without NUL or embedded carriage returns/);
}

// Verify explicit request storage is wiped, not replayed by the old export.
const {exports:e}=await WebAssembly.instantiate(compiler);
const encoder=new TextEncoder(), decoder=new TextDecoder();
const sourceBytes=encoder.encode(textOnly), inputBytes=encoder.encode('private\n');
new Uint8Array(e.memory.buffer).set(sourceBytes,e.plain_browser_input());
new Uint8Array(e.memory.buffer).set(inputBytes,e.plain_browser_stdin());
let size=e.plain_browser_request_with_input(sourceBytes.length,2,inputBytes.length);
let read=()=>JSON.parse(decoder.decode(new Uint8Array(e.memory.buffer,e.plain_browser_output(),size)));
assert.equal(read().console,'Answer? Received: private\n');
assert.ok(new Uint8Array(e.memory.buffer,e.plain_browser_stdin(),8192).every(x=>x===0));
size=e.plain_browser_request(sourceBytes.length,2);
assert.match(read().runtime_error,/There is no more input to read/);

// Actual isolated Node Worker termination during synchronous Wasm execution,
// then a new Worker with independently supplied answers. No UI claim.
function isolated(source,stdin) {
    return new Worker(`
        const {parentPort,workerData}=require('node:worker_threads');
        globalThis.self={};
        globalThis.postMessage=m=>parentPort.postMessage(m);
        (0,eval)(workerData.code);
        parentPort.postMessage({started:true});
        self.onmessage({data:{source:workerData.source,compiler:workerData.compiler,mode:2,stdin:workerData.stdin}});
    `,{eval:true,workerData:{code:worker,compiler,source,stdin}});
}
const long = 'ask "Name?" and remember the answer as name.\nset total to 0.\nwhile 1 is 1:\n  set total to total plus 1.\n';
const slow=isolated(long,'old name\n');
let completed=false;
await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('worker failed to start')),3000);
    slow.on('error',reject);
    slow.on('message',m=>{
        if(m.started){clearTimeout(timer);resolve();}
        if(m.done||m.error)completed=true;
    });
});
await new Promise(resolve=>setTimeout(resolve,75));
assert.equal(completed,false);
await slow.terminate();
const fresh=isolated(textOnly,'fresh name\n');
const freshResult=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('new worker did not finish')),3000);
    fresh.on('error',reject);
    fresh.on('message',m=>{
        if(m.error){clearTimeout(timer);reject(new Error(m.error));}
        if(m.done){clearTimeout(timer);resolve(m.done);}
    });
});
assert.equal(freshResult,'Answer? Received: fresh name\n');
await fresh.terminate();
console.log('Prewritten input: explicit original/alternate transcripts, Unicode, retries, EOF, caps, wiping and new Worker after Stop passed.');
