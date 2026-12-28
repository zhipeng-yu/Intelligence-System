// Actual loopback preview, Python worker and file downloads. No real accounts or model.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { createInterface } from 'node:readline';
import test from 'node:test';
import { setTimeout as wait } from 'node:timers/promises';

async function until(label, read) {
  const end = Date.now() + 15000;
  do {
    const value = await read();
    if (value) return value;
    await wait(150);
  } while (Date.now() < end);
  assert.fail(label + ' timed out');
}

test('offline preview and Python worker return two readable PDF versions in the same thread', { timeout: 60000 }, async t => {
  const dir = await mkdtemp(join(tmpdir(), 'ledu-workbench-test-'));
  const env = { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, TEMP: dir, TMP: dir, TMPDIR: dir };
  const preview = spawn(process.execPath, ['preview-server.mjs', '--workbench-demo', '--exit-on-stdin-close'], {
    cwd: import.meta.dirname, windowsHide: true, env: { ...env, LEDU_PREVIEW_PORT: '0' }
  });
  const closed = once(preview, 'close');
  t.after(async () => {
    preview.stdin.end();
    const result = await Promise.race([closed, wait(8000, null, { ref: false })]);
    if (!result) {
      preview.kill();
      await closed;
    }
    await rm(dir, { recursive: true, force: true, maxRetries: 3 });
    assert.deepEqual(result, [0, null], 'preview and its Python worker must exit cleanly');
  });
  preview.stderr.resume();
  const lines = createInterface({ input: preview.stdout });
  const [ready] = await once(lines, 'line', { signal: AbortSignal.timeout(10000) });
  const origin = /^Local acceptance page ready at (http:\/\/127\.0\.0\.1:\d+)$/.exec(ready)?.[1];
  assert.ok(origin && !origin.endsWith(':0') && !origin.endsWith(':8792'));

  const python = (code, input) => {
    const result = spawnSync('python', ['-I', '-B', '-X', 'utf8', '-c', code], {
      env, input, windowsHide: true, timeout: 10000
    });
    assert.equal(result.status, 0, 'check Conda base with Pillow and PyMuPDF');
    return result.stdout;
  };
  const photo = python(`
import sys
from PIL import Image, ImageDraw
photo = Image.new("RGB", (317, 139), "white")
ImageDraw.Draw(photo).text((24, 42), "Question 73    17 + 28 = ?", fill="black", font_size=18)
photo.save(sys.stdout.buffer, "PNG")
`);

  const headers = { Origin: origin };
  async function request(path, options = {}, expected = 200) {
    const r = await fetch(origin + '/api/workbench/' + path, {
      ...options, headers, redirect: 'error', signal: AbortSignal.timeout(5000)
    });
    assert.equal(r.status, expected, path);
    return r;
  }
  const status = await until('worker heartbeat', async () => {
    const value = await (await request('status')).json();
    assert.equal(value.demo, true);
    return value.online && value;
  });
  headers['X-Workbench-User'] = status.user_id;
  const standard = status.catalog.find(m => m.is_default);
  const light = status.catalog.find(m => m.id === 'gpt-6-luna');
  assert.equal(standard.multiplier, 1);
  assert.equal(light.multiplier, 0.05);
  assert.equal(standard.is_default, true);
  assert.ok(standard.efforts.includes('ultra'));
  assert.ok(!light.efforts.includes('ultra'));
  async function send(content, threadId) {
    const form = new FormData();
    form.set('request_id', crypto.randomUUID());
    form.set('content', content);
    if (threadId) {
      form.set('thread_id', threadId);
      form.set('model', light.id);
      form.set('effort', 'low');
    }
    else form.append('files', new Blob([photo], { type: 'image/png' }), '练习题.png');
    const receipt = await (await request('messages', { method: 'POST', body: form }, 202)).json();
    assert.equal(receipt.status, 'processing');
    if (threadId) assert.equal(receipt.thread_id, threadId);
    return until('worker reply', async () => {
      const { thread, messages } = await (await request('threads/' + receipt.thread_id)).json();
      if (thread.status === 'processing') return false;
      assert.equal(thread.status, 'completed');
      assert.equal(messages.at(-1).request_id, receipt.request_id);
      assert.match(messages.at(-1).content, /测试样例.*未调用模型/);
      assert.match(messages.at(-1).content, /317 × 139/);
      const chosen = threadId ? light : standard;
      const effort = threadId ? 'low' : standard.default_effort;
      assert.equal(messages.at(-1).model, chosen.id);
      assert.equal(messages.at(-1).effort, effort);
      assert.ok(messages.at(-1).content.includes(chosen.name + ' · ' + effort));
      return { thread, messages };
    });
  }
  async function download(id) {
    const r = await request('files/' + id);
    assert.equal(r.headers.get('content-type'), 'application/pdf');
    assert.match(r.headers.get('content-disposition'), /^attachment/);
    return Buffer.from(await r.arrayBuffer());
  }
  const first = await send('整理成一份练习题');
  const quota = (await (await request('status')).json()).quota;
  assert.equal(quota.used, 1000);
  assert.equal(quota.reserved, 0);
  assert.equal(quota.remaining, quota.presets.plus - quota.used);
  const original = 'files/' + first.messages[0].files[0].id;
  assert.ok(photo.equals(Buffer.from(await (await request(original)).arrayBuffer())));
  const v1 = first.messages[1].files[0].id;
  const before = await download(v1);
  const { messages } = await send('把答案单独放到最后一页，并逐页导出 PNG', first.thread.id);
  assert.deepEqual(messages.map(m => m.role), ['user', 'assistant', 'user', 'assistant']);
  assert.equal(messages[1].files[0].id, v1);
  assert.equal((await (await request('status')).json()).quota.used, 1050);
  const v2 = messages[3].files[0].id;
  assert.notEqual(v1, v2);
  const after = await download(v2);
  const images = messages[3].files.slice(1);
  assert.deepEqual(images.map(f => f.name), ['课堂练习-第1页.png', '课堂练习-第2页.png']);
  for (const image of images) {
    const path = 'files/' + image.id;
    const preview = await request(path + '?preview=1');
    assert.equal(preview.headers.get('content-disposition'), 'inline');
    assert.equal(preview.headers.get('content-type'), 'image/png');
    const bytes = Buffer.from(await preview.arrayBuffer());
    const attachment = await request(path);
    assert.match(attachment.headers.get('content-disposition'), /^attachment/);
    assert.ok(bytes.equals(Buffer.from(await attachment.arrayBuffer())));
    python(`
import io, sys
from PIL import Image
with Image.open(io.BytesIO(sys.stdin.buffer.read())) as page:
    assert page.format == "PNG" and page.size == (1190, 1684)
    page.verify()
`, bytes);
  }
  const pages = python(`
import sys, json, base64, pymupdf
for data in json.load(sys.stdin.buffer):
    with pymupdf.open(stream=base64.b64decode(data), filetype="pdf") as doc:
        assert doc[0].get_images() and all("测试样例" in page.get_text() for page in doc)
        print([p.number + 1 for p in doc if "参考答案" in p.get_text()], len(doc))
`, JSON.stringify([before, after].map(b => b.toString('base64'))));
  assert.deepEqual(pages.toString().trim().split(/\r?\n/), ['[1] 1', '[2] 2']);
  await request('files/' + v2, { method: 'DELETE' });
  await request('files/' + v2, {}, 404);
  assert.ok(before.equals(await download(v1)));
  await request('threads/' + first.thread.id, { method: 'DELETE' });
  await request('files/' + v1, {}, 404);
  await request('files/' + images[0].id + '?preview=1', {}, 404);
  await request(original, {}, 404);
});
