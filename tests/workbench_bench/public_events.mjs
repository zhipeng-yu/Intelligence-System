// Fixed SSE from the local fixture through signed App Server, Functions and Chrome.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';

const {chromium} = createRequire(join(resolve(process.argv[2]),'package.json'))('playwright-core');
const server = spawn(process.execPath, ['tests/preview-server.mjs','--workbench-demo','--native-fixture',
  '--fixture-events','--exit-on-stdin-close'], {windowsHide:true,stdio:['pipe','pipe','inherit'],
  env:{ ...process.env, LEDU_PREVIEW_PORT:'0' }});
const closed = once(server,'close');
let browser;
try {
  const [line] = await once(createInterface({input:server.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(line)?.[0];
  assert.ok(origin);
  const status = await fetch(origin+'/api/workbench/status',{headers:{Origin:origin,'X-Workbench-User':'u0'}});
  assert.equal(status.headers.get('X-Ledu-Test-Mode'),'native-fixture');
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', err=>errors.push(err.message));
  await page.goto(origin);
  await page.locator('#wbInput').fill('CHECK-EVENTS');
  const sent = page.waitForResponse(r=>r.url().endsWith('/workbench/messages'));
  await page.locator('#wbSend').click();
  const receipt = await (await sent).json();
  const root = '#wbTranscript article:last-child';
  const article = page.locator(root);
  const expected = '    前文。https://example.org/lesson 后文仍应显示。参考 '+'文'.repeat(60001)+'🙂END';
  for (const phase of ['live','final','reload']) {
    if (phase==='final') await page.locator('.wb-live').waitFor({state:'detached'});
    if (phase==='reload') await page.reload();
    await page.waitForFunction(selector=>document.querySelector(selector)?.textContent.includes('🙂END'), root,
      {timeout:15000});
    assert.equal(await page.locator('.wb-live').count(), Number(phase==='live'));
    const notes = await article.locator('.wb-commentary').allTextContents();
    assert.equal(notes.length,70);
    assert.ok(notes.every((s,i)=>s==='进度 '+i+'，解释 Token 计费规则，核对 10000000 点。key: 中文释义。'+'说明'.repeat(360)));
    const answer = article.locator('.wb-prose:not(.wb-commentary)').last();
    const body = await answer.textContent();
    assert.ok(body===expected, phase+' '+body.slice(0,65)+' '+body.length);
    assert.deepEqual(await answer.locator('a').evaluateAll(nodes=>nodes.map(n=>n.href)),
      ['https://example.org/lesson','https://example.org/article']);
    console.log(phase,notes.length,'full updates + both URLs +',body.length,'UTF-16 units');
  }
  const detail = await (await page.request.get(origin+'/api/workbench/threads/'+receipt.thread_id,
    {headers:{'X-Workbench-User':'u0'}})).json();
  assert.ok(detail.messages.at(-1).content===expected.replace('参考','[参考](https://example.org/article)'));
  assert.deepEqual(errors,[]);
} finally {
  await browser?.close();
  server.stdin.end();
  if (!await Promise.race([closed,wait(12000,null,{ref:false})])) server.kill();
  await closed;
}
