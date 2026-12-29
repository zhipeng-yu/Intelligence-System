// node tests/workbench_bench/upload_retry.mjs <directory with playwright-core installed>
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { createHash } from 'node:crypto';
import { createReadStream } from 'node:fs';
import { mkdtemp, unlink, rmdir } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(resolve(process.argv[2], 'package.json'))('playwright-core');
const dir = await mkdtemp(join(tmpdir(), 'ledu-upload-'));
const files = ['合成期末大讲义.pdf', '参考卷.pdf'].map(name => join(dir, name));
const locked = join(dir, '需要密码.pdf');
const preview = spawn(process.execPath, ['tests/preview-server.mjs', '--workbench-demo', '--exit-on-stdin-close'], {
  cwd: new URL('../../', import.meta.url), windowsHide: true, stdio: ['pipe', 'pipe', 'inherit'],
  env: { ...process.env, LEDU_PREVIEW_PORT: '0' }
});
const closed = once(preview, 'close');
async function digest(stream) {
  const hash = createHash('sha256');
  for await (const bytes of stream) hash.update(bytes);
  return hash.digest('hex');
}
let browser;
try {
  const [ready] = await once(createInterface({ input: preview.stdout }), 'line', { signal: AbortSignal.timeout(15000) });
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(ready)?.[0];
  assert.ok(origin);
  // Insert whitespace before the xref table and fix its offset. Leave all page objects intact.
  const generated = spawnSync('python', ['-B', '-c', String.raw`
import pymupdf as pdf, sys, re
with pdf.open() as doc:
    doc.new_page().insert_text((60, 70), "Synthetic upload test")
    plain = doc.tobytes()
    protected = doc.tobytes(encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw="fixture-owner",
                           permissions=pdf.PDF_PERM_PRINT | pdf.PDF_PERM_COPY)
    doc.save(sys.argv[3], encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw="fixture-owner", user_pw="fixture-open")
    assert b"/Encrypt" in protected[-2048:]
with pdf.open(sys.argv[3]) as doc:
    assert doc.needs_pass
for path, size, data in zip(sys.argv[1:3], (131775639,385536), (protected,plain)):
    xref = data.index(b"xref\n")
    pad = size - len(data)
    for _ in range(3):
        tail = re.sub(rb'startxref\n\d+', b'startxref\n' + str(xref + pad).encode(), data[xref:])
        pad = size - xref - len(tail)
    with open(path,"wb") as f:
        f.write(data[:xref])
        f.seek(pad, 1)
        f.write(tail)
    with pdf.open(path) as doc:
        assert not doc.needs_pass and doc.page_count == 1 and not doc.is_repaired
        doc[0].get_pixmap()
`, ...files, locked], { windowsHide: true });
  assert.equal(generated.status, 0, generated.stderr.toString());
  browser = await chromium.launch({ channel: 'chrome', headless: true });
  for (const width of [1440, 390]) {
    const page = await browser.newPage({ viewport: { width, height: 844 }, isMobile: width === 390 });
    const errors = [], parts = [];
    let sent = 0, started = 0, mode = 'cancel';
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => {
      if (r.method() === 'POST' && r.url() === origin + '/api/workbench/messages') sent++;
      if (r.method() === 'POST' && r.url() === origin + '/api/workbench/uploads') started++;
    });
    await page.route('**/api/workbench/uploads/*?part=*', async route => {
      const n = Number(new URL(route.request().url()).searchParams.get('part'));
      parts.push(n);
      if (n === 16 && mode === 'cancel') return route.fulfill({ status: 502, body: '<html>gateway</html>' });
      if (n === 16 && mode === 'lose') {
        const ack = await route.fetch();
        assert.equal(ack.status(), 200);
        mode = 'resume';
        return route.abort('connectionreset');
      }
      return route.continue();
    });
    try {
      await page.goto(origin);
      await page.waitForSelector('#wbFiles[accept*=".pdf"]', { state: 'attached' });
      await page.locator('#wbInput').fill('合成上传验收');
      const attach = page.locator('#wbFiles'), send = page.locator('#wbSend');
      for (const [data, reason] of [['wrong', '文件头'], ['%PDF-1.7', '结束标记']]) {
        await attach.setInputFiles({ name: '异常样张.pdf', mimeType: 'application/pdf', buffer: Buffer.from(data) });
        await send.click();
        await page.locator('#wbNotice').filter({ hasText: reason }).waitFor();
        assert.match(await page.locator('#wbNotice').innerText(), /异常样张\.pdf/);
        await page.locator('#wbDrafts .wb-remove').first().click();
      }
      await attach.setInputFiles(locked);
      await send.click();
      await page.locator('#wbNotice').filter({ hasText: /需要密码\.pdf.*需要密码/ }).waitFor({timeout:10000});
      assert.equal(sent + started, 0);
      await page.locator('#wbDrafts .wb-remove').first().click();
      await attach.setInputFiles(files);
      await page.locator('#wbDrafts .wb-file').nth(1).waitFor();
      await send.click();
      const retry = page.locator('#wbProgressText').filter({ hasText: /第 16\/16 片.*自动重试 1\/3/ });
      await retry.waitFor();
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
      await page.locator('#wbStop').click();
      await page.locator('#wbNotice').filter({ hasText: '上传已取消' }).waitFor();
      assert.equal(sent, 0);
      assert.equal(await page.locator('#wbDrafts .wb-file').count(), 2);
      await page.reload();
      await page.locator('#wbDrafts .wb-file').nth(1).waitFor({timeout:15000});
      mode = 'lose';
      await send.click();
      await retry.waitFor();
      const output = page.getByRole('button',{name:'预览 课堂练习.pdf',exact:true}).last();
      await output.waitFor({timeout:45000});
      if (width===390) await output.click();
      await page.locator('#wbViewer a[download="课堂练习.pdf"]').waitFor({timeout:5000});
      await page.locator('#wbViewer').getByRole('button',{name:'关闭',exact:true}).click();
      const href = await page.locator('a[download="合成期末大讲义.pdf"]').first().getAttribute('href');
      const original = await fetch(new URL(href, origin), { headers: { Origin: origin, 'X-Workbench-User': 'u0' } });
      assert.equal(original.status, 200);
      assert.equal(await digest(original.body), await digest(createReadStream(files[0])));
      assert.equal(started, 2);
      assert.equal(sent, 1);
      assert.deepEqual(parts.sort((a,b) => a-b), [1, ...Array.from({length:16}, (_,i)=>i+1), 16, 16]);
      assert.deepEqual(errors, []);
      console.log(width, 'locked PDF stopped before upload, readable marked PDF unchanged, cancel, reload, resume, lost ack, 1 submission, 1 PDF delivered');
    } catch (e) {
      console.error({ width, started, sent, parts, errors, notice: await page.locator('#wbNotice').textContent() });
      throw e;
    } finally { await page.close(); }
  }
} finally {
  await browser?.close();
  preview.stdin.end();
  await closed;
  for (const f of [...files,locked]) await unlink(f).catch(e => { if (e.code !== 'ENOENT') throw e; });
  await rmdir(dir);
}
