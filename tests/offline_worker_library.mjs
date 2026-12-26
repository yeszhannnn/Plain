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
const library = examples.find(e => e.name === 'library').source;
assert.equal((await run(library,0)).done, 'No problems found.\n');
assert.ok((await run(library,1)).done);
assert.equal((await run(library)).done,
    fs.readFileSync(new URL('../examples/library.expected', import.meta.url), 'utf8'));
const edited = library.replace('4.5','4.7').replace('1987','1947');
assert.equal((await run(edited)).done, `By year:
Emma by Jane Austen (1815), rated 4.0
Beloved by Toni Morrison (1947), rated 4.4
Solaris by Stanislaw Lem (1961), rated 4.2
Dune by Frank Herbert (1965), rated 4.7
Best rated: Dune
Oldest: Emma
After 1950: Solaris and Dune
Average rating: 4.325
Longest titles first: Beloved, Solaris, Emma and Dune
`);
const aliases = fs.readFileSync(new URL('offline_library_alias.eng', import.meta.url), 'utf8');
assert.equal((await run(aliases)).done, 'third, first and second\nfirst\nthird\n1\n2\n3\n1, 2 and 3\n5\n');
const refused = 'try to read the file "settings.txt" into settings, and if that fails, set settings to "nothing saved yet".\nsay settings.\n';
assert.match((await run(refused)).error, /offline Run target supports only a subset/);
console.log('Library original, edit, aliased list mutation/stable ties and unavailable file all passed.');
