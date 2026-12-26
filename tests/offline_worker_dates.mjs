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
const dates = examples.find(e => e.name === 'dates').source;
assert.equal((await run(dates,0)).done, 'No problems found.\n');
assert.ok((await run(dates,1)).done);
assert.equal((await run(dates)).done,
    fs.readFileSync(new URL('../examples/dates.expected', import.meta.url), 'utf8'));
const edited = dates.replace('2026-01-31','2024-01-31')
    .replace('2026-07-01T09:30:00Z','2026-01-01T09:30:00Z')
    .replace('2026-10-25T00','2026-03-29T00').replace('2026-10-26T00','2026-03-30T00')
    .replace('clocks go back','clocks go forward');
assert.equal((await run(edited)).done, "One month later: 2024-02-29\nTen days earlier: 2024-01-21\nDays to New Year: 1066\nLisbon: 2026-01-01T09:30:00Z\nNew York: 2026-01-01T04:30:00-05:00\nThursday, 01 January 2026 at 09:30\nBerlin: 2026-03-29T00:00:00+01:00 to 2026-03-30T00:00:00+02:00 is 23 hours: the clocks go forward that night.\n2026-12-05 is a Saturday, 1039 days after the start.\n2026-12-31 is a Thursday, 1065 days after the start.\n2027-01-15 is a Friday, 1080 days after the start.\ndate: \"2026-02-30\" is not a date written as \"YYYY-MM-DD\".\n");
const neutral = fs.readFileSync(new URL('offline_date_preview.eng', import.meta.url), 'utf8');
assert.equal((await run(neutral)).done, "2024-02-29\n2025-02-28\n1900-03-02\n2000-03-01\n2025-12-31T23:15:00+05:30\n-1\n0\n15\nMonday, 01 January 0001\n2026-07-01T06:00:00-03:30\n2026-07-01T09:30:00+05:45\n2026-07-01T04:30:00Z\n2026-03-29T03:30:00+02:00\n2026-10-25T02:30:00+01:00\n2026-03-08T01:30:00-05:00\n2026-11-01T01:30:00-04:00\n2026-03-29T02:30:00+01:00\n2026-10-25T01:30:00Z\n2025-07-07T09:05:00\n日 31 / December, Thursday\ndate: The date is outside the years 1 to 9999.\ndate: The date is outside the years 1 to 9999.\ndate: \"2026-01-01\" and \"2026-01-01T00:00:00Z\" can't be compared: only one of them has a time zone.\ndate: \"2026-02-30\" is not a date written as \"YYYY-MM-DD\".\n");

// Test each bundled transition and a second on either side against the
// published UTC-offset table; native/reference were compared separately.
const table = fs.readFileSync(new URL('../compiler-rs/src/dates/offline_zones.rs', import.meta.url), 'utf8');
const end = Number(table.match(/END: i64 = (\d+);/)[1]);
const formatUTC = t => new Date(t*1000).toISOString().replace('.000','');
const lines = [], expected = [];
function probe(zone, t, off) {
    lines.push('say "'+formatUTC(t)+'" in the time zone "'+zone+'".');
    const h = String(Math.floor(Math.abs(off)/3600)).padStart(2,'0');
    const m = String(Math.floor(Math.abs(off)/60)%60).padStart(2,'0');
    const suffix = off ? (off < 0 ? '-' : '+')+h+':'+m : 'Z';
    expected.push(formatUTC(t+off).slice(0,-1)+suffix);
}
for (const match of table.matchAll(/"([^"]+)" => &\[([\s\S]*?)\],/g)) {
    const zone = match[1];
    const rows = [...match[2].matchAll(/\((\d+), (-?\d+)\),/g)].map(m=>[Number(m[1]),Number(m[2])]);
    assert.ok(rows.length > 70,zone);
    for (let k=0;k<rows.length;k++) {
        const [t,off]=rows[k];
        if (k) probe(zone,t-1,rows[k-1][1]);
        probe(zone,t,off); probe(zone,t+1,off);
    }
    probe(zone,end-1,rows.at(-1)[1]);
}
assert.equal(lines.length,675);
for (let i=0;i<lines.length;i+=80) {
    assert.equal((await run(lines.slice(i,i+80).join('\n'))).done,
        expected.slice(i,i+80).join('\n')+'\n');
}

const refusal = /offline Run target supports only a subset/;
for (const source of [
    'say the current moment.',
    'say "2026-01-01" in the time zone "Asia/Tokyo".',
    'say "1999-12-31T23:59:59Z" in the time zone "Europe/Berlin".',
    'say "2037-01-01T00:00:00Z" in the time zone "Europe/Lisbon".',
    'say "2000-01-01T00:00:00" in the time zone "Europe/Berlin".',
]) {
    assert.equal((await run(source,0)).done, 'No problems found.\n');
    assert.match((await run(source)).error, refusal);
    const caught = 'try the following.\n  '+source+'\nif something goes wrong\n  say "incorrectly caught".\nthat\'s all.\n';
    assert.match((await run(caught)).error, refusal);
}
console.log('Dates original/edit, neutral date and DST controls, all 675 transition points and missing-zone boundaries passed.');
