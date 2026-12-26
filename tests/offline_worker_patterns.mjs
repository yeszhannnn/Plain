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
const patterns = examples.find(e => e.name === 'patterns').source;
assert.equal((await run(patterns,0)).done, 'No problems found.\n');
assert.ok((await run(patterns,1)).done);
assert.equal((await run(patterns)).done,
    fs.readFileSync(new URL('../examples/patterns.expected', import.meta.url), 'utf8'));
const edited = patterns.replace('Order 12 has 3 items for 45 dollars, sent on 2026-12-01',
    'Order 987 has 4 items for 60 euros, sent on 2027-02-10').replace('bob at home','bob@example.net')
    .replace('(ab','(cd');
assert.equal((await run(edited)).done, `987, 4, 60, 2027, 02 and 10
Order ### has # items for ## euros, sent on ####-##-##.
Dates: 2027-02-10
ana@example.com looks right.
bob@example.net looks right.
eve@example.org looks right.
It talks about money.
"matches" needs the whole text; "contains a match for" needs a part.
7 words, the longest is Order
pattern: The pattern "(cd" is not understood: a ( is not closed.
`);
const neutral = fs.readFileSync(new URL('offline_pattern_preview.eng', import.meta.url), 'utf8');
assert.equal((await run(neutral)).done, "é, A, 😀,   and 3\nA and 3\né and 😀 3\né and 😀\n$1\\x $1\\xb\na and a\naa\na, a and a\naaa and a\na, a, a and a\na\nnothing\nx\nempty whole\nwhole backtrack\nend\npattern: The pattern \"[a\" is not understood: a [ is not closed.\n");
const matrix = fs.readFileSync(new URL("offline_pattern_matrix.eng", import.meta.url), "utf8");
assert.equal((await run(matrix)).done, fs.readFileSync(new URL("offline_pattern_matrix.expected", import.meta.url), "utf8"));
const refusal = /offline Run target supports only a subset/;
const nullable = 'say every match of the pattern "(a?)*" in "aaa".';
const cap = 'say every match of the pattern "a+b" in "' + 'a'.repeat(1024) + '".';
const large = 'say "' + 'a'.repeat(300) + '" with every match of the pattern "." replaced by "' + 'x'.repeat(300) + '".';
const lengthy = 'say every match of the pattern "' + 'a'.repeat(257) + '" in "a".';
for (const unsupported of [nullable, cap, large, lengthy]) {
    assert.equal((await run(unsupported,0)).done, 'No problems found.\n');
    assert.match((await run(unsupported)).error, refusal);
    const caught = 'try the following.\n  '+unsupported+'\nif something goes wrong\n  say "incorrectly caught".\nthat\'s all.\n';
    assert.match((await run(caught)).error, refusal);
}
console.log('Patterns original/edited, codepoint matching, priority, zero-width, literal replacement, malformed pattern, and resource refusal passed.');
