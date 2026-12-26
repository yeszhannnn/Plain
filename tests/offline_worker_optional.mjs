import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const assets = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), assets);
const { wasm, worker } = assets.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);
async function run(source, mode=2) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, { self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message) });
    await self.onmessage({ data: { source, mode, compiler } });
    return messages.at(-1);
}
const example = fs.readFileSync(new URL('../examples/choices.eng', import.meta.url), 'utf8');
const source = fs.readFileSync(new URL('offline_optional.eng', import.meta.url), 'utf8');
const expected = 'Ana: 555 0100, nothing\n  next year: 1\nBob: nothing, 41\n  no phone, write a letter instead\n  next year: 42\n';
assert.equal((await run(source, 0)).done, 'No problems found.\n');
assert.ok((await run(source, 1)).done.length > 0);
assert.equal((await run(source)).done, expected);
assert.equal((await run(source.replace('age 41', 'age 0'))).done,
    expected.replace('nothing, 41', 'nothing, 0').replace('next year: 42', 'next year: 1'));
assert.match((await run(example)).error, /offline Run target supports only a subset/);
console.log('optional-field Worker subset: pass; full choices still unsupported');
