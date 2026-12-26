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
const kinds = examples.find(e => e.name === 'kinds').source;
assert.equal((await run(kinds,0)).done, 'No problems found.\n');
assert.ok((await run(kinds,1)).done);
assert.equal((await run(kinds)).done,
    fs.readFileSync(new URL('../examples/kinds.expected', import.meta.url), 'utf8'));
const edited = kinds.replace('age 5','age 2').replace('radius 1.0','radius 1.5')
    .replace('side 2.0','side 3.0').replace('"sleepy"','"curious"');
assert.equal((await run(edited)).done, `Rex is a beagle.
  says woof
Tom is an animal.
  says meow
  feels curious
Nemo is an animal.
  says hmm
oldest: Rex
dog (name: Rex, age: 3, breed: beagle)
7.07 and 9.00
16.069
`);
const neutral = fs.readFileSync(new URL('offline_inheritance.eng', import.meta.url), 'utf8');
assert.equal((await run(neutral)).done, `letter: moon
blue 4
moon
ordinary: red
red 9
letter (name: blue, weight: 3, stamp: moon)
parcel (name: red, weight: 9)
There is no item 4294967296: the list has 2 items.
There is no item 4294967297: the list has 2 items.
`);
const deep = `a parcel has a name.
a letter is a kind of parcel that has a stamp.
a postcard is a kind of letter that has a caption.
set delivered to a new postcard with name "blue", stamp "moon" and caption "hello".
say the name of delivered.
`;
assert.equal((await run(deep,0)).done, 'No problems found.\n');
assert.match((await run(deep)).error,/offline Run target supports only a subset/);
const mutate = `a parcel has a name.
a letter is a kind of parcel that has a stamp.
set sent to a new letter with name "blue" and stamp "moon".
set the name of sent to "red".
say sent.
`;
assert.equal((await run(mutate,0)).done, 'No problems found.\n');
assert.match((await run(mutate)).error,/offline Run target supports only a subset/);
console.log('Kinds original, edits, independent dispatch and explicit capability bounds passed.');
