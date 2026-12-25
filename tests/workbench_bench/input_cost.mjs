// node tests/workbench_bench/input_cost.mjs <directory with playwright-core>
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createRequire } from 'node:module';
import { resolve } from 'node:path';
import { createInterface } from 'node:readline';

const { chromium } = createRequire(resolve(process.argv[2], 'package.json'))('playwright-core');
const preview = spawn(process.execPath, ['tests/preview-server.mjs'], {
  windowsHide:true, stdio:['pipe','pipe','inherit'], env:{...process.env,LEDU_PREVIEW_PORT:'0'}
});
const closed = once(preview,'close');
let browser;
try {
  const [line] = await once(createInterface({input:preview.stdout}), 'line', {signal:AbortSignal.timeout(15000)});
  const origin = /http:\/\/127\.0\.0\.1:\d+$/.exec(line)[0];
  const id = crypto.randomUUID();
  const messages = Array.from({length:30}, (_,i) => {
    const request_id = crypto.randomUUID();
    return ['user','assistant'].map(role => ({
      request_id, role, files:[], id:i+'-'+role,
      content:role==='user' ? '问题 '+i : ('**第 '+i+' 轮** 正文和 `示例`。\n\n').repeat(40)
    }));
  }).flat();
  const thread = {id, request_id:messages.at(-1).request_id, status:'completed', title:'输入测试'};
  browser = await chromium.launch({channel:'chrome',headless:true});
  for (const width of [1440,390]) {
    const page = await browser.newPage({viewport:{width,height:844},isMobile:width===390});
    const errors = [], libraries = new Set();
    page.on('pageerror', e=>errors.push(e.message));
    await page.addInitScript(id=>sessionStorage.setItem('wb-active-u0',id),id);
    await page.route('**/*', async route=>{
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname.endsWith('/threads/'+id)) return route.fulfill({json:{thread,messages}});
      if (url.pathname.endsWith('/workbench/status')) {
        const response = await route.fetch();
        return route.fulfill({response,json:{...await response.json(),online:true,branch:true}});
      }
      if (url.pathname.endsWith('.js')) libraries.add(url.pathname);
      return route.continue();
    });
    await page.goto(origin+'/?view=workbench');
    await page.waitForFunction(()=>document.querySelectorAll('#wbTranscript article').length===60);
    const metrics = await page.locator('#wbInput').evaluate(async input=>{
      const frame = ()=>new Promise(requestAnimationFrame);
      const history = document.querySelector('#wbTranscript');
      const buttons = history.querySelectorAll('[data-branch]').length;
      const times = [], frames = [];
      let last = await frame();
      for (let i=0;i<70;i++) {
        input.value += '字';
        const start = performance.now();
        input.dispatchEvent(new InputEvent('input',{bubbles:true,data:'字'}));
        const elapsed = performance.now()-start;
        const now = await frame();
        if (i>=10) {
          times.push(elapsed);
          frames.push(now-last);
        }
        last = now;
      }
      const p95 = a=>+a.sort((a,b)=>a-b)[Math.ceil(.95*a.length)-1].toFixed(2);
      return {buttons,ms60:+times.reduce((a,b)=>a+b).toFixed(2),
        p95ms:p95(times),frameP95ms:p95(frames),framesOver25ms:frames.filter(n=>n>25).length};
    });
    assert.ok(metrics.buttons>=60);
    const input = page.locator('#wbInput');
    await input.fill('');
    const one = await input.evaluate(el=>el.offsetHeight);
    await input.fill('第一行\n第二行\n第三行');
    assert.ok(await input.evaluate(el=>el.offsetHeight)>one);
    await input.fill('行\n'.repeat(100));
    assert.ok(await input.evaluate(el=>el.scrollHeight>el.clientHeight && el.clientHeight<=200));
    await input.fill('');
    assert.equal(await input.evaluate(el=>el.offsetHeight),one);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({width,...metrics,libraries:[...libraries]}));
    await page.close();
  }
} finally {
  await browser?.close();
  if (preview.exitCode === null) preview.kill();
  await closed;
}
