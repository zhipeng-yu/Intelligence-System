// Explicit, local acceptance run. Streams 5000 MiB through the real client
// uploader, preview site and Python demo. Reserve room for two temporary copies.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { readFileSync, statfsSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';
import { runInNewContext } from 'node:vm';

const total = 5000 * 1024 * 1024;
const disk = statfsSync(tmpdir());
assert.ok(disk.bsize * disk.bavail > 3 * total, 'Need 15 GiB free in the temporary directory');
const html = readFileSync(new URL('../index.html', import.meta.url), 'utf8');
const client = { crypto, FormData, setTimeout, clearTimeout };
runInNewContext(html.slice(html.indexOf('    async function uploadWorkbenchFiles('),
  html.indexOf('    function mergeWorkbenchMessages(')), client);
const { PATH, SystemRoot, TEMP, TMP, TMPDIR } = process.env;
const preview = spawn(process.execPath, ['preview-server.mjs','--workbench-demo','--exit-on-stdin-close'], {
  cwd: import.meta.dirname, windowsHide: true,
  env: { PATH, SystemRoot, TEMP, TMP, TMPDIR, LEDU_PREVIEW_PORT: '0' }, stdio: ['pipe', 'pipe', 'inherit']
});
const closed = once(preview, 'close');
const lines = createInterface({ input: preview.stdout });
try {
  const [ready] = await once(lines, 'line', { signal: AbortSignal.timeout(15000) });
  const origin = /^Local acceptance page ready at (http:\/\/127\.0\.0\.1:\d+)$/.exec(ready)?.[1];
  assert.ok(origin);
  let n = 0;
  async function request(path, options = {}) {
    const r = await fetch(origin + '/api/workbench/' + path, { ...options, redirect: 'error',
      headers: { Origin: origin, 'X-Workbench-User': 'u0', ...options.headers } });
    if (!r.ok) throw Object.assign(new Error([options.method, path.split('/')[0], n, r.status, (await r.json()).error].join(' ')), { status: r.status });
    if (path.startsWith('files/')) return r;
    if (options.method === 'PUT') n++;
    return r.json();
  }
  const deadline = Date.now() + 15000;
  while (!(await request('status')).online) {
    assert.ok(Date.now() < deadline, 'Worker missing');
    await wait(200);
  }
  const material = new Blob([new Uint8Array(8 * 1024 * 1024).fill(65)], { type: 'application/octet-stream' });
  // Generate slices on demand to avoid ever allocating a 5 GB test string.
  const large = { name: '合成讲义.txt', size: total, type: 'text/plain',
    slice: (start,end,type) => material.slice(0,end-start,type) };
  for (const files of [[large], Array.from({ length: 500 }, (_,i) => new File(['sample'], i + '.txt', {type:'text/plain'}))]) {
    n = 0;
    const submitted = await client.deliverWorkbenchDraft({files, text:'合成材料试排'}, '', request, {
      progress(bytes,limit,idx) {
        if (files.length === 1 && bytes % (1000 * 1024 * 1024) === 0) console.log('MiB', bytes / 1048576);
        if (files.length > 1 && idx % 100 === 0 && bytes === idx*6) console.log('files', idx);
      }
    });
    assert.equal(n, files.length === 1 ? 625 : 500);
    const path = 'threads/' + submitted.thread_id;
    const end = Date.now() + 300000;
    let conversation;
    do {
      assert.ok(Date.now() < end, 'Worker result timed out');
      await wait(600);
      conversation = await request(path);
    } while (conversation.thread.status === 'processing');
    assert.equal(conversation.thread.status, 'completed');
    const [input, reply] = conversation.messages;
    assert.deepEqual(input.files.map(f => f.name), files.map(f => f.name));
    assert.equal(input.files[0].size, files[0].size);
    assert.equal(reply.files[0].mime, 'application/pdf');
    const original = await request('files/' + input.files[0].id);
    let seen = 0;
    for await (const chunk of original.body) {
      if (files.length === 1) assert.ok(chunk.every(c => c === 65));
      seen += chunk.byteLength;
    }
    assert.equal(seen, files[0].size);
    await request(path, {method:'DELETE'});
    await assert.rejects(request('files/'+input.files[0].id), {status:404});
    console.log('Passed', files.length, 'file(s), first file', seen, 'bytes, PDF result and deletion verified');
  }
} finally {
  preview.stdin.end();
  assert.deepEqual(await closed, [0,null]);
}
