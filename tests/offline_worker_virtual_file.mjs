import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
import { Worker } from 'node:worker_threads';
const globals = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), globals);
const { wasm, worker, examples } = globals.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);
async function run(source, virtualFile=null, mode=2) {
    const self={},messages=[];
    vm.runInNewContext(worker,{self,WebAssembly,TextDecoder,TextEncoder,Uint8Array,
        postMessage:m=>messages.push(m)});
    await self.onmessage({data:{source,compiler,mode,virtualFile}});
    return messages.at(-1);
}
const errors=examples.find(e=>e.name==="errors");
assert.equal(errors.run,false);
assert.equal(errors.virtualFile,true);
assert.equal((await run(errors.source,null,0)).done,'No problems found.\n');
assert.ok((await run(errors.source,null,1)).done);
const refusal=/offline Run target supports only a subset/;
assert.match((await run(errors.source)).error,refusal);
const empty={enabled:true,name:"",text:""};
const absent=fs.readFileSync(new URL('../examples/errors.expected',import.meta.url),'utf8');
assert.equal((await run(errors.source,empty)).done,absent);
assert.equal((await run(errors.source,{enabled:true,name:"other.txt",text:"not settings"})).done,absent);
const present={enabled:true,name:"settings.txt",text:"theme=bleu 😀\r\ncount=7\r\n"};
assert.equal((await run(errors.source,present)).done,"Age: 34\nSkipped. An age can't be negative, but I got -3.\nAge: 7\nSettings: theme=bleu 😀\r\ncount=7\r\n\n100 divided by 10 is 10\n100 divided by 0 does not work: Division by zero.\n100 divided by 5 is 20\n");
const edited=errors.source.replace("34, -3 and 7","50, -4 and 8").replace("10, 0 and 5","20, 0 and 25");
assert.equal((await run(edited,present)).done,"Age: 50\nSkipped. An age can't be negative, but I got -4.\nAge: 8\nSettings: theme=bleu 😀\r\ncount=7\r\n\n100 divided by 20 is 5\n100 divided by 0 does not work: Division by zero.\n100 divided by 25 is 4\n");
const query=name=>`try the following.
  say the file ${JSON.stringify(name)}.
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
`;
assert.equal((await run(query("settings.txt"),empty)).done,'file: I can\'t read the file "settings.txt".\n');
assert.equal((await run(query("Settings.txt"),present)).done,'file: I can\'t read the file "Settings.txt".\n');
assert.equal((await run(query("settings.txt"),{enabled:true,name:"settings.txt",text:""})).done,'\n');
const boundaryName="f".repeat(60)+".txt";
const boundaryText="😀".repeat(2048);
assert.equal((await run(query(boundaryName),{enabled:true,name:boundaryName,text:boundaryText})).done,boundaryText+"\n");
// Default refusal is never converted to an authored file error or a fake file.
assert.match((await run(query("settings.txt"))).error,refusal);
assert.match((await run(query("settings.txt"),{enabled:false,name:"settings.txt",text:"forbidden"})).error,/explicit enabled Run/);
for (const name of ['.','..','../settings.txt','./settings.txt','a/b','a\\b','C:foo','%2fetc','x..txt','x.',' x','x y','x\t','CON','NUL.txt','aux.TXT','COM0','COM1.txt','LPT0','LPT9','é.txt','a'.repeat(65)]) {
    assert.match((await run(query(name),present)).error,refusal);
    assert.match((await run(query("settings.txt"),{enabled:true,name,text:"no"})).error,/neutral ASCII basename|64-byte basename/);
}
for (const item of [
    {enabled:true,name:"settings.txt\0",text:"a"},
    {enabled:true,name:"settings.txt",text:"a\0b"},
    {enabled:true,name:"",text:"nonempty"},
    {enabled:true,name:"settings.txt",text:"a".repeat(8193)},
    {enabled:true,name:"settings.txt",text:"😀".repeat(2049)},
]) {
    assert.match((await run(errors.source,item)).error,/neutral ASCII basename|without NUL|8192 UTF-8/);
}
for (const unsupported of [
    'write "bad" to the file "settings.txt".',
    'delete the file "settings.txt".',
    'copy file "settings.txt" to new file "copy.txt" in blocks of 4 bytes.',
    'if the file "settings.txt" exists, say "found".',
]) {
    const wrapped = 'try the following.\n  '+unsupported+'\nif something goes wrong\n  say "incorrectly caught".\nthat\'s all.\n';
    assert.equal((await run(wrapped,present,0)).done,'No problems found.\n', unsupported + JSON.stringify(await run(wrapped,present,0)));
    assert.match((await run(wrapped,present)).error,refusal);
}

// Exports enforce independent bounds and wipe explicit file buffers even on
// normal errors. A subsequent ordinary request cannot replay or read them.
const {exports:e}=await WebAssembly.instantiate(compiler);
const enc=new TextEncoder(), dec=new TextDecoder();
const sourceBytes=enc.encode(query('settings.txt'));
const nameBytes=enc.encode(present.name), textBytes=enc.encode(present.text);
new Uint8Array(e.memory.buffer).set(sourceBytes,e.plain_browser_input());
new Uint8Array(e.memory.buffer).set(nameBytes,e.plain_browser_virtual_name());
new Uint8Array(e.memory.buffer).set(textBytes,e.plain_browser_virtual_text());
let size=e.plain_browser_request_with_resources(sourceBytes.length,2,0,1,nameBytes.length,textBytes.length);
const read=()=>JSON.parse(dec.decode(new Uint8Array(e.memory.buffer,e.plain_browser_output(),size)));
assert.equal(read().console,present.text+'\n');
assert.ok(new Uint8Array(e.memory.buffer,e.plain_browser_virtual_name(),64).every(x=>x===0));
assert.ok(new Uint8Array(e.memory.buffer,e.plain_browser_virtual_text(),8192).every(x=>x===0));
size=e.plain_browser_request(sourceBytes.length,2);
assert.match(read().message,refusal);
size=e.plain_browser_request_with_resources(sourceBytes.length,2,0,0,1,1);
assert.match(read().message,/explicit enabled Run/);
size=e.plain_browser_request_with_resources(sourceBytes.length,2,0,1,65,0);
assert.match(read().message,/oversized UTF-8 virtual filename/);

// Actual Worker boundary: terminate a long virtual-file Run, then a new
// disabled Worker refuses the same query. No live browser claim.
function isolated(source, virtualFile) {
    return new Worker(`
        const {parentPort,workerData}=require('node:worker_threads');
        globalThis.self={};globalThis.postMessage=m=>parentPort.postMessage(m);
        (0,eval)(workerData.code);
        parentPort.postMessage({started:true});
        self.onmessage({data:{source:workerData.source,compiler:workerData.compiler,mode:2,virtualFile:workerData.virtualFile}});
    `,{eval:true,workerData:{code:worker,compiler,source,virtualFile}});
}
const long='read the file "settings.txt" into settings.\nset total to 0.\nwhile 1 is 1:\n  set total to total plus 1.\n';
const slow=isolated(long,present);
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
const fresh=isolated(query("settings.txt"),null);
const freshResult=await new Promise((resolve,reject)=>{
    const timer=setTimeout(()=>reject(new Error('new worker did not finish')),3000);
    fresh.on('error',reject);
    fresh.on('message',m=>{if(m.error||m.done){clearTimeout(timer);resolve(m);}});
});
assert.match(freshResult.error,refusal);
await fresh.terminate();
console.log("Virtual file: original/edited present and absent, exact CRLF, refusal, caps, buffer clearing and new Worker after Stop passed.");
