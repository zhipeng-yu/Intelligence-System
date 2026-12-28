// node tests/workbench_bench/parity.mjs <temporary dir with playwright-core>
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { once } from 'node:events';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { setTimeout as wait } from 'node:timers/promises';

const dir = resolve(process.argv[2]);
const {chromium} = createRequire(join(dir,'package.json'))('playwright-core');
const server = spawn(process.execPath, ['tests/preview-server.mjs','--workbench-demo','--native-fixture',
  '--fixture-parity','--exit-on-stdin-close'], {windowsHide:true,stdio:['pipe','pipe','inherit'],
  env:{ ...process.env, LEDU_PREVIEW_PORT:'0' }});
const closed = once(server,'close');
let browser;
try {
  const [line] = await once(createInterface({input:server.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(line)?.[0];
  assert.ok(origin);
  async function api(path, data) {
    const headers = { Origin:origin, 'X-Workbench-User':'u0' };
    let body = data;
    if (data && !(data instanceof FormData)) {
      headers['Content-Type']='application/json';
      body=JSON.stringify(data);
    }
    const res = await fetch(origin+'/api/workbench/'+path, {headers,body,method:data?'POST':'GET'});
    assert.equal(res.headers.get('X-Ledu-Test-Mode'),'native-fixture');
    assert.ok(res.ok, path+' '+res.status);
    return path.startsWith('files/') ? res.text() : res.json();
  }
  async function until(test) {
    for (let i=0; i<300; i++) {
      const result = await test();
      if (result) return result;
      await wait(200);
    }
    throw Error('timeout: '+test);
  }
  await until(async () => (await api('status')).online);
  let thread='', request;
  async function send(content) {
    const data = new FormData();
    if(thread) data.set('thread_id',thread);
    request = crypto.randomUUID();
    data.set('request_id',request);
    data.set('content',content);
    thread = (await api('messages',data)).thread_id;
  }
  const progress = () => api('threads/'+thread+'/progress?live=1&request_id='+request);
  const signal = (kind,message='') => api('signals/'+request,{kind,message,nonce:crypto.randomUUID()});
  const final = async (expected='completed') => until(async () => {
    const state = await api('threads/'+thread);
    if (state.thread.status==='processing') return;
    assert.equal(state.thread.status,expected,state.messages.at(-1).content.slice(-100));
    return state.messages.at(-1);
  });
  await send('CHECK-ORIG01');
  const q = await until(async () => (await progress()).question);
  await api('questions/'+request,{question_id:q.id,answers:['VALUE37']});
  await until(async () => (await progress()).activity?.steps.some(s=>s.kind==='answer'));
  await signal('steer','ADD91');
  assert.equal((await final()).content,'first complete');
  await send('CHECK-TWO02');
  await until(async () => (await progress()).activity?.steps.some(s=>s.kind==='commandExecution'));
  await signal('stop');
  assert.match((await final('failed')).content,/已按你的要求停止/);
  await send('CHECK-RESUME01');
  const resumed = await final();
  assert.equal(resumed.content,'rollout and index OK');
  assert.equal(resumed.receipt.tokens,300);
  console.log('Native context + tool-read index, answer and steer exactly once, new usage 300');
  browser = await chromium.launch({channel:'chrome',headless:true});
  const page = await browser.newPage();
  await page.goto(origin);
  const post = async (text, files=[]) => {
    await page.locator('#wbInput').fill(text);
    if(files.length) {
      await page.locator('#wbFiles[accept*=".txt"]').setInputFiles(files);
      await page.locator('#wbDrafts .wb-file-name').nth(files.length-1).waitFor({state:'attached'});
    }
    const sent = page.waitForResponse(res=>res.url().endsWith('/workbench/messages'), {timeout:60000});
    await page.locator('#wbSend').click();
    const response = await sent;
    assert.equal(response.status(),202);
    thread = (await response.json()).thread_id;
    const result = await final();
    await page.waitForFunction(() => !document.querySelector('.wb-live') && document.querySelector('#wbTranscript article:last-child:not(.wb-user)'));
    return result;
  };
  const mixed = await post('CHECK-FILES',[{name:'source.txt', mimeType:'text/plain', buffer:Buffer.from('ORIGINAL')}]);
  assert.ok(mixed.content.startsWith('    保留缩进'),mixed.content);
  assert.deepEqual(mixed.files.map(f=>f.name),['report.txt','chart.svg','final.txt']);
  assert.ok(mixed.activity.original.includes('[缺失](lost.txt)'));
  const issues = mixed.activity.steps.filter(step => step.kind==='delivery' && step.state==='failed').map(s=>s.title);
  assert.ok(issues.some(s=>s.includes('broken.pptx')) && issues.some(s=>s.includes('lost.txt')));
  const bytes = await Promise.all(mixed.files.map(f=>api('files/'+f.id)));
  assert.equal(bytes[0],'PASS');
  assert.match(bytes[1],/<svg /);
  assert.equal(bytes[2],'FINAL');
  await page.reload();
  const link = page.getByText('来源 · source.txt',{exact:true});
  await link.waitFor();
  await page.getByRole('button',{name:'更多回复操作'}).last().click();
  await page.getByText('查看回答原文',{exact:true}).click();
  assert.equal(await page.locator('.wb-raw-answer').textContent(),mixed.activity.original);
  assert.equal(await page.locator('.wb-raw-answer a').count(),0);
  assert.equal(await (await page.request.get(await link.evaluate(a=>a.href))).text(),'ORIGINAL');
  assert.ok((await page.locator('.wb-entry:not(.wb-user) .wb-prose p').last().textContent()).includes('    保留缩进'));
  console.log('Source, indentation, TXT + SVG + named file; absent, malformed and draft excluded');
  for(const [id,expected] of [['LONG','文'.repeat(60001)],['EMOJI','文'.repeat(59999)+'🙂']]) {
    const msg = await post('CHECK-'+id);
    assert.ok(msg.content===expected,id+' body mismatch: '+msg.content.length);
    await page.reload();
    await page.waitForFunction(text=>document.querySelector('#wbTranscript article:last-child .wb-prose')?.textContent===text,expected);
    console.log(id, 'exact DOM after reload, UTF-16 length', expected.length);
  }
  const sample = spawnSync('python',['-B','-c', "from PIL import Image\nfrom pathlib import Path\nimport sys\nfor n in range(9): Image.new('RGB',(1280,1024),(n,20,40)).save(Path(sys.argv[1])/f'{n}.png',compress_level=0)",dir],{windowsHide:true});
  assert.equal(sample.status,0);
  const files = Array.from({length:9},(_,i)=>join(dir,i+'.png'));
  const hashes = await Promise.all(files.map(async file=>createHash('sha256').update(await readFile(file)).digest('hex')));
  const images = await post('CHECK-IMAGES',files);
  assert.deepEqual(images.content.split(' '),hashes);
  console.log('9 PNGs >32 MiB, all 9 native input_image hashes identical, order preserved');
  assert.equal((await api('status')).quota.reserved,0);
} finally {
  await browser?.close();
  server.stdin.end();
  if (!await Promise.race([closed,wait(12000,null,{ref:false})])) server.kill();
  await closed;
}
