// node tests/workbench_bench/office.mjs <temporary directory>
// Office for Windows + synthetic teacher + real local worker, loopback Responses.
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { once } from 'node:events';
import { readFile, writeFile } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { createRequire } from 'node:module';
import { setTimeout as wait } from 'node:timers/promises';

const dir = resolve(process.argv[2]);
const root = new URL('../../', import.meta.url);
const prepare = spawnSync('python', ['-B','-m','tests.workbench_bench.office',dir,'--generate'],
  { cwd:root, stdio:'inherit', windowsHide:true });
assert.equal(prepare.status, 0);
const host = spawn(process.execPath, ['tests/preview-server.mjs','--workbench-demo','--native-fixture',
  '--exit-on-stdin-close'], {cwd:root, stdio:['pipe','pipe','inherit'], windowsHide:true,
  env:{...process.env,LEDU_PREVIEW_PORT:'0'}});
const close = once(host,'close');
try {
  const [ready] = await once(createInterface({input:host.stdout}),'line',{signal:AbortSignal.timeout(20000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(ready)[0];
  const headers = {Origin:origin};
  async function api(path,body,format='json') {
    const response = await fetch(origin+'/api/workbench/'+path,{
      method: body ? 'POST':'GET', body, headers:body === '{}' ? {...headers,'Content-Type':'application/json'} : headers,
      signal:AbortSignal.timeout(15000)
    });
    assert.equal(response.headers.get('X-Ledu-Test-Mode'),'native-fixture');
    if (!response.ok) throw Error(path+' '+response.status+' '+await response.text());
    if (format === 'png') assert.equal(response.headers.get('Content-Type'),'image/png');
    return format === 'json' ? response.json() : Buffer.from(await response.arrayBuffer());
  }
  const deadline=Date.now()+150000;
  const pause=async()=>{assert.ok(Date.now()<deadline && host.exitCode===null); await wait(400);};
  while (!(await api('status')).online) await pause();
  headers['X-Workbench-User']=(await api('status')).user_id;
  const payload=new FormData();
  payload.set('request_id',crypto.randomUUID());
  payload.set('content','检查原版式');
  const sources = new Map();
  for (const name of ['report.docx','chart.xlsx','show.pptx']) {
    const bytes=await readFile(join(dir,name));
    sources.set(name,bytes);
    payload.append('files',new File([bytes],name));
  }
  const {thread_id}=await api('messages',payload);
  const thread=()=>api('threads/'+thread_id);
  const files=(await thread()).messages[0].files;
  assert.equal(files.length,3);
  const start=Date.now();
  await Promise.all(files.map(async f=>{
    const path='files/'+f.id+'/preview';
    let info=await api(path,'{}');
    while (['queued','running'].includes(info.status)) {
      await pause();
      info=await api(path,'{}');
    }
    assert.deepEqual(info,{status:'completed',pages:2},f.name+JSON.stringify(info));
    for (let i=1;i<=2;i++) {
      const png=await api(path+'/'+i,null,'png');
      assert.equal(png.subarray(1,4).toString(),'PNG');
      assert.equal(Math.max(png.readUInt32BE(16),png.readUInt32BE(20)),1920);
      await writeFile(join(dir,f.name+'-api-'+i+'.png'),png);
    }
    assert.deepEqual(await api('files/'+f.id,null,'bytes'),sources.get(f.name));
    assert.deepEqual(await api(path,'{}'),info);
    console.log(f.name, 'two pages, originals unchanged, cached', Date.now()-start, 'ms');
  }));
  while ((await thread()).thread.status==='processing') await pause();
  const before=(await api('status')).quota;
  assert.equal(before.reserved,0);
  assert.equal((await thread()).messages.length,2);
  console.log('single conversation turn, quota',before.used);
  if (process.argv[3]) {
    const {chromium}=createRequire(join(resolve(process.argv[3]),'package.json'))('playwright-core');
    const browser=await chromium.launch({channel:'chrome',headless:true});
    try {
      for (const width of [1440,390]) {
        const mobile=width===390;
        const page=await browser.newPage({viewport:{width,height:mobile?844:900},hasTouch:mobile,isMobile:mobile});
        const errors=[];
        page.on('pageerror',error=>errors.push(error.message));
        await page.goto(origin);
        if (mobile) await page.locator('#wbDrawerButton').click();
        await page.locator('#wbRecentToggle').click();
        await page.locator('#wbHistory .wb-thread[data-id="'+thread_id+'"]').first().click();
        const viewer=page.locator('#wbViewer');
        for (const name of sources.keys()) {
          await page.getByRole('button',{name:'预览 '+name,exact:true}).first().click();
          const actual=viewer.locator('.wb-original');
          await actual.locator('img[alt$="第 1 页"]').waitFor();
          if (name.endsWith('pptx')) {
            await actual.getByText('放映',{exact:true}).click();
            await page.keyboard.press('ArrowRight');
          } else {
            await actual.getByText('下一页',{exact:true}).click();
          }
          await actual.locator('img[alt$="第 2 页"]').waitFor();
          if (name.endsWith('xlsx')) {
            await actual.getByText('上一页',{exact:true}).click();
            await actual.locator('img[alt$="第 1 页"]').waitFor();
          }
          assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
          await page.screenshot({path:join(dir,width+'-'+name+'.png'),animations:'disabled'});
          if (name.endsWith('pptx')) await actual.getByText('退出放映',{exact:true}).click();
          await viewer.getByRole('button',{name:'关闭',exact:true}).click();
        }
        assert.deepEqual(errors,[]);
        await page.close();
        console.log(width,'Office layout, chart, second page and slideshow passed');
      }
    } finally { await browser.close(); }
  }
} finally {
  host.stdin.end();
  if (!await Promise.race([close,wait(15000,null,{ref:false})])) host.kill();
  assert.deepEqual(await close,[0,null]);
}
