import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const assets = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), assets);
const { wasm, worker, examples } = assets.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);

async function run(source, mode) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, { self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message) });
    await self.onmessage({ data: { source, mode, compiler } });
    const final = messages.at(-1);
    assert.equal(final.error, undefined);
    return { ...final, output: messages.filter(m => typeof m.out === 'string').map(m => m.out).join('') +
        (typeof final.done === 'string' ? final.done : '') };
}

assert.equal(examples.length, 14);
assert.equal(examples.filter(e => e.run).length, 12);
for (const example of examples) {
    const checked = await run(example.source, 0);
    const explained = await run(example.source, 1);
    assert.equal(checked.done, 'No problems found.\n', example.name);
    assert.ok(explained.done?.length, example.name);
    if (example.run) {
        const actual = await run(example.source, 2);
        const expected = fs.readFileSync(new URL('../examples/' + example.name + '.expected', import.meta.url), 'utf8');
        assert.equal(actual.output, expected, example.name);
    }
}
console.log('14 Check/Explain and 12 exact Worker Run cases passed (not browser UI)');
