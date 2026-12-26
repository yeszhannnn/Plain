import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

const globals = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), globals);
const { wasm, worker } = globals.plainOfflineAssets;
const compiler = await WebAssembly.compile(Buffer.from(wasm, 'base64'));
assert.deepEqual(WebAssembly.Module.imports(compiler), []);
async function run(source, mode=2) {
    const self = {}, messages = [];
    vm.runInNewContext(worker, {self, WebAssembly, TextDecoder, TextEncoder, Uint8Array,
        postMessage: message => messages.push(message)});
    await self.onmessage({data: {source, mode, compiler}});
    return messages.at(-1);
}
const declarations = `a contact has a name, a phone (text or nothing) and an age (number or nothing).
set bob to a new contact with name "Bob" and age 41.
`;
const jsonSource = declarations + String.raw`say (bob as json) and then ("{\"name\": \"Eve\", \"phone\": null}" as a contact).
`;
const expected = '{"name": "Bob", "phone": null, "age": 41} contact (name: Eve, phone: nothing, age: nothing)\n';
assert.equal((await run(jsonSource, 0)).done, 'No problems found.\n');
assert.ok((await run(jsonSource, 1)).done);
assert.equal((await run(jsonSource)).done, expected);
assert.equal((await run(jsonSource.replace('age 41', 'age 0'))).done, expected.replace('41}', '0}'));
const roundtrip = declarations + `set restored to ((bob as json) as a contact).
say restored and then (restored as json).
`;
assert.equal((await run(roundtrip)).done,
    'contact (name: Bob, phone: nothing, age: 41) {"name": "Bob", "phone": null, "age": 41}\n');
const read = doc => declarations + 'say (' + JSON.stringify(doc) + ' as a contact).\n';
assert.equal((await run(read('{"name":"Eve","phone":"","age":0}'))).done,
    'contact (name: Eve, phone: , age: 0)\n');
for (const doc of ['{"name":"One","name":"Two"}', '{"name":"A","extra":[]}',
    '{"name":"A","age":1e2}', '{"name":"A","phone":"\\u0000"}',
    '{"name":"A","phone":"' + 'a'.repeat(4096) + '"}']) {
    const result = await run(read(doc));
    assert.match(result.error, /offline Run target supports only a subset/);
}
const multiword = String.raw`a contact has a first name (text), a phone (text or nothing) and an age (number or nothing).
set person to ("{\"first_name\": \"Café\", \"phone\": null, \"age\":0}" as a contact).
say person and then (person as json).
`;
assert.equal((await run(multiword)).done,
    'contact (first name: Café, phone: nothing, age: 0) {"first_name": "Café", "phone": null, "age": 0}\n');
console.log('record JSON subset: roundtrip and bounded refusal passed');
