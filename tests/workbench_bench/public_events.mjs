// Fixed SSE from the local fixture through signed App Server, Functions and Chrome.
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';

const {chromium} = createRequire(join(resolve(process.argv[2]),'package.json'))('playwright-core');
const timing = process.argv.includes('--timing');
const server = spawn(process.execPath, ['tests/preview-server.mjs','--workbench-demo','--native-fixture',
  timing?'--fixture-stream':'--fixture-events','--exit-on-stdin-close'], {windowsHide:true,stdio:['pipe','pipe',timing?'pipe':'inherit'],
  env:{ ...process.env, LEDU_PREVIEW_PORT:'0' }});
const arrivals = [];
if (timing) createInterface({input:server.stderr}).on('line',line=>{
  if (/^first-text \d+$/.test(line)) arrivals.push(Number(line.split(' ')[1]));
  else console.error(line);
});
async function measure(page) {
  for (let i=0;i<3;i++) for (const [label,letter,length] of [['LONG','春',100],['PAUSE','秋',100],['SHORT','夏',12]]) {
    await page.evaluate(letter=>{
      window.trace = [];
      window.observer = new MutationObserver(()=>{
        const text = document.querySelector('#wbTranscript article:last-child .wb-prose:not(.wb-commentary)')?.textContent;
        if (text?.startsWith(letter) && window.trace.at(-1)?.[1]!==text.length) window.trace.push([Date.now(),text.length]);
      });
      window.observer.observe(document.body,{childList:true,subtree:true,characterData:true});
    },letter);
    await page.locator('#wbInput').fill(label);
    const sent = Date.now();
    await page.locator('#wbSend').click();
    await page.waitForFunction(n=>window.trace.at(-1)?.[1]===n,length,{timeout:20000});
    await page.locator('.wb-live').waitFor({state:'detached'});
    const trace = await page.evaluate(()=>{ window.observer.disconnect(); return window.trace; });
    assert.equal(await page.locator('#wbTranscript article:last-child .wb-prose').last().textContent(),letter.repeat(length));
    assert.ok(trace.every((row,j)=>!j || row[1]>trace[j-1][1]));
    const start = arrivals.shift();
    assert.ok(start>=sent && start<=trace[0][0]);
    const gaps = trace.slice(1).map(([at],j)=>at-trace[j][0]).sort((a,b)=>a-b);
    console.log(JSON.stringify({label,sourceMs:start-sent,firstMs:trace[0][0]-start,firstChars:trace[0][1],
      updates:trace.length,medianGapMs:gaps[Math.floor(gaps.length/2)]}));
  }
}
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
  if (timing) await measure(page);
  else await checkEvents(page,origin);
  assert.deepEqual(errors,[]);
} finally {
  await browser?.close();
  server.stdin.end();
  if (!await Promise.race([closed,wait(12000,null,{ref:false})])) server.kill();
  await closed;
}

async function checkEvents(page,origin) {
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
}
