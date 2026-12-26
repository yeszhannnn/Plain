import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';
const globals = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), globals);
const { wasm, worker, examples } = globals.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);
async function run(source, mode=2) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, {self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message)});
    await self.onmessage({data: {source, compiler, mode}});
    return messages.at(-1);
}
const neutral = fs.readFileSync(new URL('offline_choices_dispatch.eng', import.meta.url), 'utf8');
assert.equal((await run(neutral, 0)).done, 'No problems found.\n');
assert.ok((await run(neutral, 1)).done);
assert.equal((await run(neutral)).done, 'ticket ending 1234\nvoucher\nreceipt blue\n');
assert.equal((await run(neutral.replace('AB1234', 'AB9876'))).done, 'ticket ending 9876\nvoucher\nreceipt blue\n');
assert.equal((await run(neutral.replace('AB1234', 'A'))).done, 'ticket ending\nvoucher\nreceipt blue\n');
const original = examples.find(row => row.name === 'choices');
assert.equal(original.run, true);
const originalExpected = fs.readFileSync(new URL('../examples/choices.expected', import.meta.url), 'utf8');
assert.equal((await run(original.source)).done, originalExpected);
assert.equal((await run(original.source.replace('age 41', 'age 0'))).done,
    originalExpected.replace('nothing, 41', 'nothing, 0').replace('next year: 42', 'next year: 1')
        .replace('"age": 41', '"age": 0'));
const faults = `to report a number
  say "Before" and then the number.
  fail with "Bad value" as "sample".
that's all.
try the following.
  report 7.
if something goes wrong
  say the error kind and then ":" and then the error.
that's all.
say "Ready".
`;
assert.equal((await run(faults)).done, 'Before 7\nsample: Bad value\nReady\n');
const globalWrite = `set count to 1.
to nudge tally by a number
  set count to count plus the number.
that's all.
nudge tally by 2.
say count.
`;
assert.equal((await run(globalWrite, 0)).done, 'No problems found.\n');
assert.match((await run(globalWrite)).error, /offline Run target supports only a subset/);
console.log('Choices flat kind commands: dispatch, edits, faults and global-scope refusal passed');
